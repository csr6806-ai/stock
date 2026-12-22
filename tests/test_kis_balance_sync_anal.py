"""한투 잔고 연속조회 · sync 안전장치 · 계좌분석 종목 단위 실패. python -m unittest tests.test_kis_balance_sync_anal"""

from __future__ import annotations

import unittest
from unittest import mock

from trading.external_account import Holding, PositionEval, ExternalPortfolio, manager


class InquireBalancePaginationTest(unittest.TestCase):
    def test_ctx_from_body_root_not_output2(self) -> None:
        from kis import kis_account

        pages = [
            {
                "output1": [
                    {
                        "pdno": "005930",
                        "prdt_name": "삼성전자",
                        "hldg_qty": "10",
                        "pchs_avg_pric": "70000",
                        "prpr": "71000",
                        "pchs_amt": "700000",
                        "evlu_amt": "710000",
                    }
                ],
                "output2": [{"dnca_tot_amt": "1000"}],
                "ctx_area_fk100": "FK1",
                "ctx_area_nk100": "NK1",
                "_tr_cont": "M",
            },
            {
                "output1": [
                    {
                        "pdno": "A000660",
                        "prdt_name": "하이닉스",
                        "hldg_qty": "4",
                        "pchs_avg_pric": "100000",
                        "prpr": "110000",
                        "pchs_amt": "400000",
                        "evlu_amt": "440000",
                    }
                ],
                "output2": [{"dnca_tot_amt": "1000"}],
                "ctx_area_fk100": "",
                "ctx_area_nk100": "",
                "_tr_cont": "D",
            },
        ]
        calls: list[dict] = []

        def fake_raw(**kw):
            calls.append(dict(kw))
            return pages[len(calls) - 1]

        with mock.patch.object(kis_account, "inquire_balance_raw", side_effect=fake_raw):
            out = kis_account.inquire_balance_all()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["ctx_fk"], "FK1")
        self.assertEqual(calls[1]["ctx_nk"], "NK1")
        self.assertEqual(calls[1]["tr_cont"], "N")
        self.assertEqual(len(out["output1"]), 2)

        from kis.kis_adapter import to_standard_portfolio

        pf = to_standard_portfolio(out)
        self.assertIn("005930", pf.positions)
        self.assertIn("000660", pf.positions)  # A000660 → 000660


class SyncEmptyLiveGuardTest(unittest.TestCase):
    def test_apply_blocked_when_live_empty(self) -> None:
        from kis.kis_external_sync import apply_sync, format_diff_report, diff_holdings
        from kis.kis_session import KisSessionError

        acct = "한투"
        rows = [Holding("005930", "삼성전자", 10, 70000.0)]
        with mock.patch.object(manager, "find", return_value=acct), \
                mock.patch.object(manager, "holdings", return_value=rows), \
                mock.patch.object(manager, "replace") as replace, \
                mock.patch.object(manager, "mark_synced"):
            with self.assertRaises(KisSessionError) as cm:
                apply_sync(acct, live=[], force=False)
            self.assertIn("실잔고 0건", str(cm.exception))
            replace.assert_not_called()

            text = format_diff_report(
                acct,
                diff_holdings(rows, []),
                applied=False,
                json_count=1,
                live_count=0,
                empty_live_blocked=True,
            )
            self.assertIn("apply 를 막았습니다", text)
            self.assertIn("apply force", text)

    def test_apply_force_allows_empty(self) -> None:
        from kis.kis_external_sync import apply_sync

        acct = "한투"
        rows = [Holding("005930", "삼성전자", 10, 70000.0)]
        with mock.patch.object(manager, "find", return_value=acct), \
                mock.patch.object(manager, "holdings", side_effect=[rows, []]), \
                mock.patch.object(manager, "replace") as replace, \
                mock.patch.object(manager, "mark_synced"):
            holdings, diffs = apply_sync(acct, live=[], force=True)
            replace.assert_called_once()
            self.assertTrue(any(d.kind == "del" for d in diffs))
            self.assertEqual(holdings, [])


class AnalyzeResilienceTest(unittest.TestCase):
    def test_one_stock_exception_does_not_abort(self) -> None:
        from kis.kis_external_portfolio import analyze_external_account_kis

        h1 = Holding("005930", "삼성전자", 10, 70000.0)
        h2 = Holding("000660", "하이닉스", 4, 100000.0)
        p1 = PositionEval(h1, 71000, 1.0, "")
        p2 = PositionEval(h2, 110000, 1.0, "")
        pf = ExternalPortfolio("한투", "한국투자증권", [p1, p2])

        def fake_score(code, name="", **kw):
            if code == "005930":
                raise RuntimeError("boom")
            return "일봉 데이터 부족"

        with mock.patch("kis.kis_external_portfolio.score_stock_kis", side_effect=fake_score), \
                mock.patch("kis.kis_external_portfolio.time.sleep"), \
                mock.patch("kis.kis_external_portfolio.record_position_actions"), \
                mock.patch("kis.kis_external_portfolio.get_account_state", return_value={}):
            analysis = analyze_external_account_kis(pf)
        self.assertEqual(len(analysis.rows), 2)
        notes = {r.position.holding.code: r.score_note for r in analysis.rows}
        self.assertIn("채점 예외", notes["005930"])
        self.assertIn("일봉", notes["000660"])

    def test_passes_atr_and_mfe(self) -> None:
        from kis.kis_external_portfolio import analyze_external_account_kis

        h = Holding("005930", "삼성전자", 10, 70000.0)
        pf = ExternalPortfolio("한투", "한국투자증권", [PositionEval(h, 71000, 1.0, "")])
        item = mock.Mock()
        item.total = 80
        item.chart.metrics = {"atr_pct": 3.5}
        item.chart.market_panic = False
        item.chart.regime_label = "Bull"
        item.chart.plan = {}
        seen = {"atr": None, "mfe": None}

        def fake_hard(rules, market_state="", atr_pct=None):
            seen["atr"] = atr_pct
            return -8.0

        def fake_stagnant(action, return_pct, days, rules, **kw):
            seen["mfe"] = kw.get("mfe_pct")
            return action

        with mock.patch("kis.kis_external_portfolio.score_stock_kis", return_value=item), \
                mock.patch("kis.kis_external_portfolio.time.sleep"), \
                mock.patch("kis.kis_external_portfolio.record_position_actions"), \
                mock.patch("kis.kis_external_portfolio.get_account_state", return_value={"005930": {"peak_pnl_pct": 4.2}}), \
                mock.patch("kis.kis_external_portfolio.effective_hard_stop_pct", side_effect=fake_hard), \
                mock.patch("kis.kis_external_portfolio.apply_stagnant_overlay", side_effect=fake_stagnant), \
                mock.patch("kis.kis_external_portfolio.stagnant_base_eligible", return_value=False):
            analyze_external_account_kis(pf)
        self.assertEqual(seen["atr"], 3.5)
        self.assertEqual(seen["mfe"], 4.2)


if __name__ == "__main__":
    unittest.main()
