"""매수·매도 판단 이력 · watch real 스냅샷 기록과 복기 사후 검증.  python -m unittest tests.test_decision_log"""

import csv
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading import signal_log
from trading import trade_review as tr


def _item(code: str, total: int, *, news_blocked: bool = False):
    br = SimpleNamespace(supply_100=total, chart_100=50, aux_100=50)
    chart = SimpleNamespace(code=code, name=f"종목{code}", metrics={"close": 1000})
    return SimpleNamespace(chart=chart, total=total, news_blocked=news_blocked, score_breakdown=lambda: br)


def _cand(code: str, *, ordered=False, error="", skip=""):
    return SimpleNamespace(code=code, ordered=ordered, error=error, skip=skip, label="1차 매수 진입", qty=3)


class _TempLog(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "signal_log.csv"
        self._patch = mock.patch.object(signal_log, "LOG_PATH", self.path)
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def rows(self) -> dict[str, dict]:
        return {f"{r['source']}:{r['code']}:{r['account']}": r for r in signal_log.load_signals()}


class BuyDecisionTest(_TempLog):
    def test_every_screened_item_gets_a_decision(self) -> None:
        items = [_item("000001", 75), _item("000002", 72), _item("000003", 68), _item("000004", 55),
                 _item("000005", 40, news_blocked=True), _item("000006", 66)]
        cands = [_cand("000001", ordered=True), _cand("000002", skip="계좌 비중 20% 한도"),
                 _cand("000003", error="주문 실패: 잔고 부족"), _cand("000006")]
        added = signal_log.record_buy_decisions("auto_buy", items, cands, 60)
        rows = self.rows()
        self.assertEqual(added, 6)
        self.assertEqual((rows["auto_buy:000001:"]["action"], rows["auto_buy:000001:"]["note"]), ("매수 주문", "1차 매수 진입 3주"))
        self.assertEqual((rows["auto_buy:000002:"]["action"], rows["auto_buy:000002:"]["note"]), ("매수 스킵", "계좌 비중 20% 한도"))
        self.assertEqual(rows["auto_buy:000003:"]["action"], "매수 실패")
        self.assertEqual(rows["auto_buy:000004:"]["note"], "점수 미달 (55점 < 기준 60점)")
        self.assertEqual(rows["auto_buy:000005:"]["note"], "치명적 악재 (AI 뉴스)")
        self.assertEqual(rows["auto_buy:000006:"]["note"], "예산 소진·미배정")
        self.assertEqual(rows["auto_buy:000004:"]["total"], "55")

    def test_same_day_skip_then_order_both_kept(self) -> None:
        signal_log.record_buy_decisions("auto_buy", [_item("000001", 58)], [], 60)
        signal_log.record_buy_decisions("auto_buy", [_item("000001", 58)], [], 60)  # 같은 판단은 1건
        signal_log.record_buy_decisions("auto_buy", [_item("000001", 61)], [_cand("000001", ordered=True)], 60)
        actions = sorted(r["action"] for r in signal_log.load_signals())
        self.assertEqual(actions, ["매수 스킵", "매수 주문"])

    def test_run_auto_buy_records_below_score(self) -> None:
        from trading import auto_buy

        total = SimpleNamespace(ranked=[_item("000001", 55), _item("000002", 48)], news_blocked=[])
        cfg = {"min_score": 60, "panic_mode": "block", "max_stocks": 30, "limit_ticks": 2}
        with mock.patch.object(auto_buy, "get_auto_buy_settings", return_value=cfg), \
                mock.patch.object(auto_buy, "get_market_status", return_value={}), \
                mock.patch.object(auto_buy, "get_portfolio", return_value=SimpleNamespace(positions={})), \
                mock.patch.object(auto_buy.fractional, "reconcile"), \
                mock.patch.object(auto_buy, "run_total", return_value=total) as run_total:
            result = auto_buy.run_auto_buy("host", 1_000_000, "1")
        self.assertIsNone(run_total.call_args.kwargs["log_source"])
        self.assertEqual(result.ranked, [])
        self.assertEqual({r["action"] for r in signal_log.load_signals()}, {"매수 스킵"})
        self.assertEqual(len(signal_log.load_signals()), 2)


class SellDecisionTest(_TempLog):
    @staticmethod
    def _opp(code, score, verdict, ret=-2.0, price=10000):
        return SimpleNamespace(code=code, error="", data_error=False, price=price, top_score=score, risk_score=score,
                               profit_score=10, verdict=verdict, return_pct=ret)

    def test_sell_decisions(self) -> None:
        h = lambda code: SimpleNamespace(code=code, name=f"보유{code}")  # noqa: E731
        result = SimpleNamespace(
            items=[(h("A1"), self._opp("A1", 75, "매도 강력 권장")), (h("A2"), self._opp("A2", 30, "안정 보유", 4.5)),
                   (h("A3"), self._opp("A3", 55, "비중 축소")), (h("A4"), self._opp("A4", 52, "비중 축소"))],
            pending=[SimpleNamespace(code="A1", mode="전량(3/3)", qty=10, sell_type="위험 트랙")],
            blocked={"A3": "쿨다운 중"},
            satisfied={"A4"},
        )
        self.assertEqual(signal_log.record_sell_decisions("auto_sell", result), 4)
        rows = self.rows()
        self.assertEqual(rows["auto_sell:A1:"]["action"], "매도 대상")
        self.assertTrue(rows["auto_sell:A2:"]["note"].startswith("점수 미달 (안정 보유) · 매도 30점"))
        self.assertEqual((rows["auto_sell:A2:"]["total"], rows["auto_sell:A2:"]["pnl_pct"]), ("30", "4.50"))
        self.assertEqual(rows["auto_sell:A3:"]["action"], "매도 보류")
        self.assertTrue(rows["auto_sell:A4:"]["note"].startswith("누적 목표 달성"))


class ExternalSnapshotTest(_TempLog):
    @staticmethod
    def _pf(account: str, price: int):
        holding = SimpleNamespace(code="035720", name="카카오", qty=10, avg_price=40000.0)
        pos = SimpleNamespace(holding=holding, price=price, return_pct=(price / 40000 - 1) * 100)
        return SimpleNamespace(account=account, evaluated=[pos], weight_pct=lambda p: 100.0)

    def test_same_code_in_two_accounts_and_daily_dedupe(self) -> None:
        signal_log.record_external_snapshot(self._pf("한투", 32000))
        signal_log.record_external_snapshot(self._pf("삼증", 32000))
        signal_log.record_external_snapshot(self._pf("한투", 33000))  # 같은 날 두 번째 조회는 무시
        rows = self.rows()
        self.assertEqual(set(rows), {"real_eval:035720:한투", "real_eval:035720:삼증"})
        self.assertEqual((rows["real_eval:035720:한투"]["pnl_pct"], rows["real_eval:035720:한투"]["weight"]), ("-20.00", "100.00"))
        self.assertEqual(rows["real_eval:035720:한투"]["entry"], "32000")

    def test_old_header_file_migrated(self) -> None:
        old = ["date", "time", "source", "code", "name", "entry", "total", "supply", "chart", "aux", "action",
               "ret5", "ret10", "ret20"]
        with self.path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(old)
            w.writerow(["20261001", "10:00", "recmtotal", "A", "A", "1000", "75", "", "", "", "", "2.0", "", ""])
        signal_log.record_external_snapshot(self._pf("한투", 32000))
        with self.path.open(encoding="utf-8-sig", newline="") as f:
            self.assertEqual(next(csv.reader(f)), signal_log.FIELDS)
        rows = signal_log.load_signals()
        self.assertEqual((rows[0]["ret5"], rows[0]["account"]), ("2.0", ""))
        self.assertEqual(rows[1]["account"], "한투")


class ReviewSectionTest(unittest.TestCase):
    @staticmethod
    def _row(source, code, action, note="", ret5="", total="", **extra):
        row = {"date": "20261010", "source": source, "code": code, "name": f"N{code}", "action": action,
               "note": note, "ret5": ret5, "ret10": "", "ret20": "", "total": total, "account": "", "pnl_pct": "", "weight": ""}
        row.update(extra)
        return row

    def test_decision_and_external_sections(self) -> None:
        signals = [
            self._row("auto_buy", "B1", "매수 주문", "1차 매수 진입 3주", "3.0", "72"),
            self._row("auto_buy", "B2", "매수 스킵", "점수 미달 (55점 < 기준 60점)", "8.5", "55"),
            self._row("watch_buy", "B3", "매수 스킵", "점수 미달 (50점 < 기준 60점)", "-4.0", "50"),
            self._row("auto_buy", "B4", "매수 스킵", "계좌 비중 20% 한도", "", "70"),
            self._row("auto_sell", "S1", "매도 대상", "전량(3/3) 10주", "-5.0", "75"),
            self._row("auto_sell", "S2", "매도 스킵", "점수 미달 (안정 보유) · 매도 30점", "-6.2", "30"),
            self._row("real_eval", "R1", "보유", account="한투", pnl_pct="-10", weight="60", date="20261008"),
            self._row("real_eval", "R2", "보유", account="한투", pnl_pct="-20", weight="40", date="20261008"),
            self._row("real_eval", "R1", "보유", account="한투", pnl_pct="-5", weight="50", date="20261010", ret5="2.0"),
            self._row("real_eval", "R2", "보유", account="한투", pnl_pct="-25", weight="50", date="20261010"),
        ]
        review = tr.TradeReview(date(2026, 10, 1), date(2026, 10, 30), "paper")
        text = tr.format_review_report(review, signals)
        self.assertIn("[매수 판단 사후 검증]", text)
        self.assertIn("- 매수 주문: 1건 · 5일 +3.00% (적중 100%, n=1)", text)
        self.assertIn("- 매수 스킵 · 점수 미달: 2건 · 5일 +2.25% (적중 50%, n=2)", text)
        self.assertIn("- 매수 스킵 · 필터·예산·악재: 1건 · 수익률 미확정", text)
        self.assertIn("> 놓친 상승: NB2 10/10 55점 → 5일 +8.50% (점수 미달 (55점 < 기준 60점))", text)
        self.assertIn("- 매도 대상 (승인 요청): 1건 · 5일 -5.00% (적중 100%, n=1)", text)
        self.assertIn("- 매도 스킵 · 점수 미달: 1건 · 5일 -6.20% (적중 0%, n=1)", text)
        self.assertIn("> 놓친 하락: NS2 10/10 30점 → 5일 -6.20%", text)
        self.assertIn("[4] 타사 계좌 추이 (watch real)", text)
        self.assertIn("* 한투: 10/08 -14.0% → 10/10 -15.0% (기록 2일 · 최근 2종목 · 비중 가중 수익률)", text)
        self.assertIn(" - 최대 손실: NR2 -25.0% (비중 50.0%)", text)

    def test_empty_sections(self) -> None:
        review = tr.TradeReview(date(2026, 10, 1), date(2026, 10, 30), "paper")
        text = tr.format_review_report(review, [])
        self.assertIn("- 기록 없음 (auto buy · watch buy 실행부터 기록)", text)
        self.assertIn("- 기록 없음 (auto sell · watch sell 실행부터 기록)", text)
        self.assertIn("* 기록 없음 (watch real {계좌} 실행", text)


if __name__ == "__main__":
    unittest.main()
