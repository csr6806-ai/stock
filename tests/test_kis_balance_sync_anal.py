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


class PaperModeLedgerTest(unittest.TestCase):
    """모의 로그인 잔고가 실계좌 등록 잔고 분석·저장에 끼어들지 않는다."""

    ROWS = [Holding("005930", "삼성전자", 10, 70000.0)]

    def test_apply_refused_in_paper_even_with_force(self) -> None:
        from kis import kis_external_sync as sync
        from kis.kis_session import KisSessionError

        for live in ([], [Holding("000660", "하이닉스", 1, 1.0)]):
            with mock.patch.object(sync, "get_mode", return_value="paper"), \
                    mock.patch.object(manager, "find", return_value="한투"), \
                    mock.patch.object(manager, "holdings", return_value=self.ROWS), \
                    mock.patch.object(manager, "replace") as replace:
                with self.assertRaises(KisSessionError):
                    sync.apply_sync("한투", live=live, force=True)
                replace.assert_not_called()

    def test_basis_note(self) -> None:
        from kis import kis_external_sync as sync

        def note(mode, **fetch):
            with mock.patch.object(sync, "get_mode", return_value=mode), \
                    mock.patch.object(manager, "holdings", return_value=self.ROWS), \
                    mock.patch.object(sync, "fetch_kis_holdings", **fetch) as f:
                return sync.ledger_basis_note("한투", 1), f

        text, fetch = note("paper", return_value=[])
        self.assertIn("모의 로그인", text)
        fetch.assert_not_called()
        self.assertIn("실잔고 0건", note("real", return_value=[])[0])
        self.assertIn("조회 실패", note("real", side_effect=RuntimeError("x"))[0])
        self.assertEqual(note("real", return_value=self.ROWS)[0], "")

    def _run_anal(self, mode: str) -> str:
        from kis import kis_external_sync as sync
        from telegram.commands import kis_watch_real_cmd as cmd

        pf = ExternalPortfolio("한투", "한국투자증권", [PositionEval(self.ROWS[0], 71000, 1.0, "")])
        sent: list[str] = []
        with mock.patch.object(sync, "get_mode", return_value=mode), \
                mock.patch.object(sync, "fetch_kis_holdings", return_value=[]), \
                mock.patch.object(cmd, "is_logged_in", return_value=True), \
                mock.patch.object(cmd.watch_real_cmd, "_account_or_err", return_value="한투"), \
                mock.patch.object(manager, "holdings", return_value=self.ROWS), \
                mock.patch.object(cmd, "calculate_external_portfolio_kis", return_value=pf), \
                mock.patch.object(cmd, "analyze_external_account_kis"), \
                mock.patch.object(cmd, "diagnose_account"), \
                mock.patch("trading.watch_real_gemini.enrich_watch_real_anal"), \
                mock.patch("trading.watch_real_hooks.after_anal"), \
                mock.patch.object(cmd, "format_external_analysis_report", return_value="리포트 본문"), \
                mock.patch.object(cmd, "start_locked", side_effect=lambda _n, job: job()), \
                mock.patch.object(cmd, "send_message_get_id", return_value=1), \
                mock.patch.object(cmd, "flush_outbound"), \
                mock.patch.object(cmd, "edit_message", side_effect=lambda _i, t: sent.append(t)):
            cmd.handle_kis_watch_real("anal 한투")
        return sent[0]

    def test_anal_continues_when_live_empty(self) -> None:
        for mode, reason in (("paper", "모의 로그인"), ("real", "실잔고 0건")):
            text = self._run_anal(mode)
            self.assertTrue(text.startswith("리포트 본문"))
            self.assertIn(reason, text)
            self.assertNotIn("중단", text)

    def test_relabel_not_doubled(self) -> None:
        from telegram.commands.kis_watch_real_cmd import _relabel

        self.assertEqual(
            _relabel("watch real anal 한투 / kis watch real 한투 sync"),
            "kis watch real anal 한투 / kis watch real 한투 sync",
        )


class DailyFramePagingTest(unittest.TestCase):
    """기간별시세 1회 100건 제한 — MA120 채점에 필요한 일봉을 나눠 받는다."""

    @staticmethod
    def _api(listed_days: int):
        import pandas as pd
        from datetime import date

        days = [d.date() for d in pd.bdate_range(end=date.today(), periods=listed_days)]

        def fake(code, *, start, end, **_):
            hit = [d for d in days if start <= d <= end][-100:]
            return {
                "output2": [
                    {
                        "stck_bsop_date": f"{d:%Y%m%d}",
                        "stck_clpr": str(10000 + d.toordinal() % 97 * 10),
                        "stck_oprc": "10000",
                        "stck_hgpr": "11500",
                        "stck_lwpr": "9500",
                        "acml_vol": "1000000",
                        "acml_tr_pbmn": "50000000000",
                    }
                    for d in reversed(hit)
                ]
            }

        return fake

    def test_collects_130_unique_sorted_days_and_scores(self) -> None:
        from kis import kis_chart_data
        from kis.kis_stock_score import evaluate_stock_kis

        with mock.patch.object(kis_chart_data, "inquire_daily_chart", side_effect=self._api(400)) as api:
            df = kis_chart_data.load_daily_frame_kis("005930")
            self.assertEqual(api.call_count, 2)
            self.assertEqual(len(df), 130)
            self.assertTrue(df["date"].is_unique and df["date"].is_monotonic_increasing)
            result = evaluate_stock_kis("005930", "삼성전자")
        self.assertTrue(result.scored, result.error)
        self.assertGreater(result.metrics.get("ma120", 0), 0)

    def test_short_history_reports_reason(self) -> None:
        from kis import kis_chart_data
        from kis.kis_stock_score import evaluate_stock_kis

        with mock.patch.object(kis_chart_data, "inquire_daily_chart", side_effect=self._api(70)):
            result = evaluate_stock_kis("005930", "신규상장")
        self.assertFalse(result.scored)
        self.assertIn("일봉 70일", result.error)

    def test_second_page_failure_keeps_first(self) -> None:
        from kis import kis_chart_data

        api = self._api(400)
        calls = []

        def flaky(code, **kw):
            calls.append(kw)
            if len(calls) > 1:
                raise RuntimeError("초당 제한")
            return api(code, **kw)

        with mock.patch.object(kis_chart_data, "inquire_daily_chart", side_effect=flaky):
            df = kis_chart_data.load_daily_frame_kis("005930")
        self.assertGreaterEqual(len(df), 61)


if __name__ == "__main__":
    unittest.main()
