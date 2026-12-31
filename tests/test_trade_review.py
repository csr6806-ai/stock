"""매매 복기 — FIFO 청산 짝짓기 · 주문 근거 연결 · 통계 · 추천 성과 기록 · 리포트.  python -m unittest tests.test_trade_review"""

import csv
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading import signal_log, trade_journal
from trading import trade_review as tr
from utils import trade_log_paths

HEADER = ["체결시간", "종목명", "매수매도", "가격", "수량", "전략", "남은주식수량"]


def _fill(day: str, hhmm: str, name: str, side: str, price: int, qty: int, strategy: str) -> tr.Fill:
    return tr.Fill(datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M"), name, side, price, qty, strategy)


def _journal(day: str, hhmm: str, name: str, side: str, strategy: str, reason: str) -> dict:
    return {"일시": f"{day} {hhmm}:00", "모드": "paper", "코드": "000000", "종목명": name, "구분": side,
            "수량": "", "전략": strategy, "사유": reason}


class RoundTripTest(unittest.TestCase):
    def test_fifo_partial_and_reasons(self) -> None:
        fills = [
            _fill("2026-10-01", "09:10", "카카오", "매수", 40000, 10, "auto_buy"),
            _fill("2026-10-02", "09:10", "카카오", "매수", 50000, 10, "auto_buy"),
            _fill("2026-10-03", "10:00", "카카오", "매도", 45000, 15, "auto_stop"),
            _fill("2026-10-05", "10:00", "카카오", "매도", 52000, 3, "stls_익절"),
            _fill("2026-10-05", "11:00", "NAVER", "매도", 180000, 2, "telegram"),
        ]
        journal = [
            _journal("2026-10-01", "09:09", "카카오", "buy", "auto_buy", "종합 72점 · 신규 진입 (본점70)"),
            _journal("2026-10-03", "09:59", "카카오", "sell", "auto_stop", "손절가 이탈 (60초 확인) · 현재가 45,000원"),
        ]
        review = tr.build_round_trips(fills, journal, "paper", date(2026, 10, 1))
        first, second = review.trips
        self.assertEqual(first.qty, 15)
        self.assertAlmostEqual(first.entry_price, (40000 * 10 + 50000 * 5) / 15)
        self.assertAlmostEqual(first.pnl, (45000 - first.entry_price) * 15)
        self.assertEqual(first.entry_reason, "종합 72점 · 신규 진입 (본점70)")
        self.assertEqual(first.exit_category, "자동 청산 · 손절가 이탈 (60초 확인)")
        self.assertEqual(second.entry_price, 50000)
        self.assertEqual(second.exit_category, "스탑로스 익절")
        self.assertEqual(review.open_names, {"카카오": 2})
        self.assertEqual(review.unmatched_sells, 1)

    def test_exits_before_window_excluded_but_consume_lots(self) -> None:
        fills = [
            _fill("2026-09-01", "09:00", "A", "매수", 100, 10, "auto_buy"),
            _fill("2026-09-02", "09:00", "A", "매도", 110, 4, "trst"),
            _fill("2026-10-02", "09:00", "A", "매도", 120, 6, "trst"),
        ]
        review = tr.build_round_trips(fills, [], "paper", date(2026, 10, 1))
        self.assertEqual(len(review.trips), 1)
        self.assertEqual(review.trips[0].qty, 6)
        self.assertEqual(review.open_names, {})

    def test_stats(self) -> None:
        mk = lambda p_in, p_out: tr.RoundTrip("x", 10, datetime(2026, 10, 1), p_in, datetime(2026, 10, 3), p_out, "auto_buy", "trst")  # noqa: E731
        s = tr.trip_stats([mk(100, 120), mk(100, 90), mk(100, 95)])
        self.assertEqual((s.n, s.wins), (3, 1))
        self.assertAlmostEqual(s.total_pnl, 200 - 100 - 50)
        self.assertAlmostEqual(s.profit_factor, 200 / 150)
        self.assertAlmostEqual(s.payoff, 200 / 75)
        self.assertAlmostEqual(s.avg_hold_days, 2.0)
        self.assertIsNone(tr.trip_stats([]))


class CorrelationTest(unittest.TestCase):
    def test_strength_labels(self) -> None:
        self.assertEqual(tr.correlation_strength_label(0.82), "강한 양의 상관")
        self.assertEqual(tr.correlation_strength_label(-0.75), "강한 음의 상관")
        self.assertEqual(tr.correlation_strength_label(0.15), "낮은 상관")
        self.assertEqual(tr.correlation_strength_label(0.5), "중간 양의 상관")

    def test_correlation_pearson(self) -> None:
        self.assertAlmostEqual(tr.correlation([1, 2, 3], [2, 4, 6]), 1.0)
        self.assertIsNone(tr.correlation([1, 2], [1, 2]))


class LoadFillsTest(unittest.TestCase):
    def test_reads_mode_csv_and_skips_comments_and_zero_price(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(trade_log_paths, "_LOG_DIR", Path(tmp)):
            with (Path(tmp) / "20261001_paper.csv").open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(HEADER)
                w.writerow(["2026-10-01 09:10:00", "카카오", "매수", "40000", "10", "auto_buy", "10"])
                w.writerow(["2026-10-01 10:10:00", "카카오", "매도", "0", "10", "auto_stop", "0"])
                w.writerow(["# --- 장마감정리 2026-10-01", "", "", "", "", "", ""])
            with (Path(tmp) / "20261017_paper.csv").open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(HEADER)
                w.writerow(["2026-10-16 14:22:12", "카카오뱅크", "매도", "20549", "56", "체결보정", "112"])
            fills, bad, weekend = tr.load_fills(date(2026, 10, 1), date(2026, 10, 17), "paper")
        self.assertEqual(len(fills), 1)
        self.assertEqual((bad, weekend), (1, 1))

    def test_christmas_fill_file_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(trade_log_paths, "_LOG_DIR", Path(tmp)):
            with (Path(tmp) / "20261225_paper.csv").open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(HEADER)
                w.writerow(["2026-12-25 09:13:51", "한화오션", "매수", "53603", "61", "체결보정", "61"])
            fills, bad, closed = tr.load_fills(date(2026, 12, 25), date(2026, 12, 25), "paper")
        self.assertEqual(fills, [])
        self.assertEqual((bad, closed), (0, 1))


class SignalLogTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._patch = mock.patch.object(signal_log, "LOG_PATH", Path(self._tmp.name) / "signal_log.csv")
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def _item(self, code: str, total: int):
        br = SimpleNamespace(supply_100=total, chart_100=50, aux_100=50)
        chart = SimpleNamespace(code=code, name=code, metrics={"close": 1000})
        return SimpleNamespace(chart=chart, total=total, score_breakdown=lambda: br)

    def test_dedupe_same_day_source_code(self) -> None:
        self.assertEqual(signal_log.record_total_items("recmtotal", [self._item("A", 75), self._item("B", 55)]), 2)
        self.assertEqual(signal_log.record_total_items("recmtotal", [self._item("A", 80)]), 0)
        self.assertEqual(signal_log.record_total_items("watch", [self._item("A", 80)]), 1)
        rows = signal_log.load_signals()
        self.assertEqual([(r["source"], r["code"], r["total"]) for r in rows],
                         [("recmtotal", "A", "75"), ("recmtotal", "B", "55"), ("watch", "A", "80")])

    def test_forward_returns(self) -> None:
        signal_log.record_total_items("recmtotal", [self._item("A", 75)])
        today = date.today()
        dates = [f"{today - timedelta(days=1) + timedelta(days=i):%Y%m%d}" for i in range(30)]
        frame = __import__("pandas").DataFrame({"date": dates, "close": [1000 + 10 * i for i in range(30)]})
        with (
            mock.patch("trading.recm_log.daily_closes", return_value=frame),
            mock.patch("trading.recm_scoring.intraday_volume_factor", return_value=1.0),
            mock.patch.object(signal_log, "_API_SLEEP_SEC", 0),
        ):
            filled, still = signal_log.update_forward_returns("host")
        row = signal_log.load_signals()[0]
        self.assertEqual(filled, 3)
        self.assertEqual(still, 0)
        self.assertEqual(row["ret5"], f"{(1060 / 1000 - 1) * 100:.2f}")


class ReportTest(unittest.TestCase):
    def test_report_sections(self) -> None:
        trips = [
            tr.RoundTrip("카카오", 10, datetime(2026, 10, 1), 40000, datetime(2026, 10, 3), 44000, "auto_buy", "auto_stop",
                         "종합 72점 · 신규 진입 (본점70)", "1차 익절 · 현재가 44,000원"),
            tr.RoundTrip("NAVER", 2, datetime(2026, 10, 2), 200000, datetime(2026, 10, 6), 180000, "telegram", "stls_손절"),
        ]
        review = tr.TradeReview(date(2026, 9, 18), date(2026, 10, 17), "paper", trips, {"삼성전자": 3}, 1, 0)
        today = f"{date(2026, 10, 1):%Y%m%d}"
        signals = [
            {"date": today, "source": "recmtotal", "total": "75", "action": "", "ret5": "2.0", "ret10": "", "ret20": ""},
            {"date": today, "source": "real_anal", "total": "45", "action": "전량 손절", "ret5": "-3.0", "ret10": "", "ret20": ""},
        ]
        text = tr.format_review_report(review, signals)
        self.assertIn("[1] 전략별 성과 분석", text)
        self.assertIn("[2] 매매 복기 (최근 30일 · 모의투자)", text)
        self.assertIn("청산 2건 (종목 2개) · 미청산 1종목", text)
        self.assertIn("* 승률: 50.0% (수익 1 / 손실 1)", text)
        self.assertIn("1. auto buy: 1건", text)
        self.assertIn("자동 청산 · 1차 익절: 1건", text)
        self.assertIn(" - 진입 10/01 40,000원 · auto buy (종합 72점 · 신규 진입)", text)
        self.assertIn("진입 기록 없는 매도 1건 제외", text)
        self.assertIn("[3] 추천·판단 성과", text)
        self.assertIn("- 70점 이상: 5일 +2.00% (적중 100%, n=1)", text)
        self.assertIn("- 전량 손절: 5일 -3.00% (적중 100%, n=1)", text)


def _inv(day: date, *, fq: int, close: int = 10000) -> "InvestorDay":
    """외국인 순매수 fq주 (금액 = fq × 종가), VWAP = 종가."""
    from trading.kiwoom_tr_manager import InvestorDay

    volume = 100_000
    return InvestorDay(
        dt=f"{day:%Y%m%d}", close=close, volume=volume, value=close * volume // 1_000_000,
        individual=0, foreign=round(fq * close / 1_000_000), institution=0, pension=0, trust=0,
        private_fund=0, fin_invest=0, foreign_qty=fq,
    )


ENTRY, EXIT = datetime(2026, 10, 1, 9, 30), datetime(2026, 10, 5, 14, 0)


def _history(hold_qty: list[int], *, entry_close: int = 10000) -> list:
    """진입 전 60일 외국인 매일 +10,000주 (누적 +600,000주 · 평단 10,000원) + 진입일부터 보유 기간 수량."""
    before = [_inv(ENTRY.date() - timedelta(days=i), fq=10_000, close=entry_close) for i in range(1, 61)]
    hold = [_inv(ENTRY.date() + timedelta(days=i), fq=q, close=12000) for i, q in enumerate(hold_qty)]
    return before + hold


class SmartMoneyReviewTest(unittest.TestCase):
    def test_flow_thresholds(self) -> None:
        self.assertEqual(tr.hold_flow(600_000, 0), tr.FLOW_KEEP)
        self.assertEqual(tr.hold_flow(600_000, -179_999), tr.FLOW_DECREASE)
        self.assertEqual(tr.hold_flow(600_000, -180_000), tr.FLOW_EXIT)
        self.assertEqual(tr.hold_flow(600_000, None), "")
        self.assertEqual(tr.hold_flow(0, 1000), "")

    def test_entry_vwap_excludes_entry_day_and_flow_states(self) -> None:
        # 보유 기간 종가 12,000원은 진입 전 평단(10,000원)에 섞이면 안 된다 (체결 시점에 몰랐던 값)
        cases = {
            tr.FLOW_KEEP: [5_000, -2_000, 1_000, 0, 0],
            tr.FLOW_DECREASE: [-20_000] * 5,
            tr.FLOW_EXIT: [-40_000] * 5,
        }
        for flow, hold in cases.items():
            check = tr.smart_money_check(_history(hold), ENTRY, EXIT)
            self.assertEqual((check.entity, check.flow), ("외국인", flow), flow)
            self.assertAlmostEqual(check.avg_price, 10000, delta=1)
            self.assertEqual(check.entry_net_qty, 600_000)
            self.assertEqual(check.hold_net_qty, sum(hold))
            self.assertEqual(check.hold_days, 5)
        keep = tr.smart_money_check(_history(cases[tr.FLOW_KEEP]), ENTRY, EXIT)
        self.assertEqual(keep.hold_low_qty, 0)
        dip = tr.smart_money_check(_history([1_000, -30_000, 40_000, 0, 0]), ENTRY, EXIT)
        self.assertEqual((dip.flow, dip.hold_low_qty), (tr.FLOW_KEEP, -29_000))

    def test_gap_pct_and_missing_data(self) -> None:
        trip = tr.RoundTrip("삼성전자", 10, ENTRY, 10500, EXIT, 11000, "auto_buy", "trst", code="005930")
        self.assertIsNone(trip.main_gap_pct)
        trip.smart = tr.smart_money_check(_history([0] * 5), ENTRY, EXIT)
        self.assertAlmostEqual(trip.main_gap_pct, 5.0, places=1)
        self.assertIsNone(tr.smart_money_check(_history([0] * 5)[:5], ENTRY, EXIT))  # 진입 전 10거래일 미만

    def test_no_qty_data_means_no_flow_verdict(self) -> None:
        days = [_inv(ENTRY.date() - timedelta(days=i), fq=10_000) for i in range(1, 61)]
        days = [replace(d, foreign_qty=0) for d in days]
        days += [_inv(ENTRY.date() + timedelta(days=i), fq=0) for i in range(5)]
        check = tr.smart_money_check(days, ENTRY, EXIT)
        self.assertEqual(check.flow, "")
        self.assertIsNone(check.hold_net_qty)

    def test_attach_fetches_once_per_code_and_skips_unknown(self) -> None:
        trips = [
            tr.RoundTrip("삼성전자", 10, ENTRY, 10500, EXIT, 11000, "auto_buy", "trst", code="005930"),
            tr.RoundTrip("삼성전자", 5, ENTRY, 10200, datetime(2026, 10, 2, 10), 10800, "auto_buy", "trst", code="005930"),
            tr.RoundTrip("옛종목", 1, ENTRY, 100, EXIT, 90, "telegram", "trst", code=tr.UNKNOWN_CODE),
            tr.RoundTrip("에러종목", 1, ENTRY, 100, EXIT, 90, "telegram", "trst", code="000660"),
        ]
        review = tr.TradeReview(date(2026, 10, 1), date(2026, 10, 5), "paper", trips)
        calls = []

        def fake_fetch(host, code, *, base_dt, min_rows):
            calls.append((host, code, base_dt, min_rows))
            if code == "000660":
                raise RuntimeError("429")
            return _history([5_000] * 5)

        self.assertEqual(tr.attach_smart_money(review, "host", fetch=fake_fetch), 2)
        self.assertTrue(review.smart_checked)
        self.assertIn(("host", "005930", "20261005", 3 + 60 + tr.SMART_MONEY_ROW_MARGIN), calls)
        self.assertEqual(len(calls), 2)
        self.assertEqual(trips[0].smart.flow, tr.FLOW_KEEP)
        self.assertIsNone(trips[2].smart)
        self.assertIsNone(trips[3].smart)

    def test_report_lines(self) -> None:
        win = tr.RoundTrip("삼성전자", 10, ENTRY, 10500, EXIT, 11000, "auto_buy", "trst", code="005930")
        loss = tr.RoundTrip("카카오", 10, ENTRY, 9800, EXIT, 9000, "auto_buy", "trst", code="035720")
        win.smart = tr.smart_money_check(_history([5_000] * 5), ENTRY, EXIT)
        loss.smart = tr.smart_money_check(_history([-40_000] * 5), ENTRY, EXIT)
        review = tr.TradeReview(date(2026, 10, 1), date(2026, 10, 5), "paper", [win, loss], smart_checked=True)
        text = tr.format_review_report(review, [])
        self.assertIn("[주포 수급 복기]", text)
        self.assertIn("* 연결: 2/2건 (매수 주포 2 · 하방 주포 0)", text)
        self.assertIn(" - 평단 위 진입: 1건 · 승률 100%", text)
        self.assertIn(" - 평단 이하 진입: 1건 · 승률 0%", text)
        self.assertIn("* [보유중수급] 유지: 1건", text)
        self.assertIn("* [보유중수급] 이탈: 1건", text)
        self.assertIn(" - [주포평단괴리] +5.00% (진입 10,500원 · 외국인 평단 10,000원)", text)
        self.assertIn(" - [보유중수급] 이탈 (외국인 보유 5거래일 순매수 -200,000주", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")

    def test_report_before_login_explains(self) -> None:
        trip = tr.RoundTrip("삼성전자", 10, ENTRY, 10500, EXIT, 11000, "auto_buy", "trst", code="005930")
        text = tr.format_review_report(tr.TradeReview(date(2026, 10, 1), date(2026, 10, 5), "paper", [trip]), [])
        self.assertIn("> 로그인 후 복기하면 ka10059", text)
        self.assertNotIn("[주포평단괴리]", text)


class JournalTest(unittest.TestCase):
    def test_register_order_writes_reason(self) -> None:
        from trading import trade_log

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(trade_journal, "JOURNAL_PATH", Path(tmp) / "j.csv"), \
                mock.patch("trading.portfolio_manager.invalidate_portfolio"):
            trade_log.register_order("A005930", "sell", strategy="auto_stop", qty=3, reason="1차 익절", stk_nm="삼성전자")
            rows = trade_journal.load_journal()
            trade_log._expected.clear()
        self.assertEqual(rows[0]["코드"], "005930")
        self.assertEqual((rows[0]["구분"], rows[0]["전략"], rows[0]["사유"], rows[0]["종목명"]), ("sell", "auto_stop", "1차 익절", "삼성전자"))


class CommandTest(unittest.TestCase):
    def test_routes_and_usage(self) -> None:
        from telegram.commands import review_cmd
        from telegram.commands.dispatch import dispatch_command

        self.assertIn("사용법", review_cmd.handle_review("복기 abc"))
        with mock.patch.object(review_cmd.threading, "Thread") as thread:
            self.assertEqual(dispatch_command("복기 7"), "")
            self.assertEqual(dispatch_command("/review"), "")
        self.assertEqual(thread.call_count, 2)


if __name__ == "__main__":
    unittest.main()
