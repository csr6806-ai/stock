"""복기 근거 연결 — 체결보다 늦게 기록된 주문 근거 허용 · 연결률은 저널 도입 이후 기준 · 청산 효율 · 장 시간 공통 함수.
python -m unittest tests.test_journal_linking"""

import unittest
from datetime import date, datetime

from trading import trade_review as tr


def _fill(ts: str, name: str, side: str, price: int, qty: int, strategy: str, code: str = "036460") -> tr.Fill:
    return tr.Fill(datetime.strptime(ts, "%Y-%m-%d %H:%M:%S"), name, side, price, qty, strategy, code)


def _journal(ts: str, side: str, strategy: str, reason: str, code: str = "036460") -> dict:
    return {"일시": ts, "모드": "paper", "코드": code, "종목명": "한국가스공사", "구분": side, "수량": "",
            "전략": strategy, "사유": reason}


class GraceMatchTest(unittest.TestCase):
    def test_journal_written_seconds_after_fill_is_linked(self) -> None:
        fills = [
            _fill("2026-10-19 12:04:10", "한국가스공사", "매수", 36000, 137, "telegram"),
            _fill("2026-10-21 09:16:40", "한국가스공사", "매도", 36500, 56, "auto_sell"),
        ]
        journal = [
            _journal("2026-10-19 12:04:27", "buy", "telegram", ""),
            _journal("2026-10-21 09:16:45", "sell", "auto_sell", "매도 진단 재료 소멸 비중 축소 1/3 · 위험 40점"),
        ]
        (trip,) = tr.build_round_trips(fills, journal, "paper", date(2026, 10, 19)).trips
        self.assertTrue(trip.entry_linked)
        self.assertEqual(trip.entry_reason, "")
        self.assertTrue(trip.exit_linked)
        self.assertEqual(trip.exit_reason, "매도 진단 재료 소멸 비중 축소 1/3 · 위험 40점")

    def test_journal_far_after_fill_or_other_day_not_linked(self) -> None:
        fills = [
            _fill("2026-10-19 12:00:00", "한국가스공사", "매수", 36000, 10, "auto_buy"),
            _fill("2026-10-21 09:00:00", "한국가스공사", "매도", 36500, 10, "auto_sell"),
        ]
        journal = [
            _journal("2026-10-19 12:02:01", "buy", "auto_buy", "종합 72점"),  # 121초 뒤 = 다른 주문
            _journal("2026-10-20 15:00:00", "sell", "auto_sell", "전날 기록"),
        ]
        (trip,) = tr.build_round_trips(fills, journal, "paper", date(2026, 10, 19)).trips
        self.assertFalse(trip.entry_linked)
        self.assertFalse(trip.exit_linked)

    def test_prefers_latest_prior_record_within_grace(self) -> None:
        fills = [
            _fill("2026-10-19 10:00:00", "한국가스공사", "매수", 36000, 10, "auto_buy"),
            _fill("2026-10-19 14:00:30", "한국가스공사", "매도", 36500, 10, "auto_stop"),
        ]
        journal = [
            _journal("2026-10-19 09:59:50", "buy", "auto_buy", "종합 72점"),
            _journal("2026-10-19 11:00:00", "sell", "auto_stop", "1차 익절 (오전 주문)"),
            _journal("2026-10-19 14:00:40", "sell", "auto_stop", "손절가 이탈 (방금 주문)"),
        ]
        (trip,) = tr.build_round_trips(fills, journal, "paper", date(2026, 10, 19)).trips
        self.assertEqual(trip.entry_reason, "종합 72점")
        self.assertEqual(trip.exit_reason, "손절가 이탈 (방금 주문)")


class CoverageTest(unittest.TestCase):
    def _trip(self, entry: str, exit_: str, *, entry_linked=False, exit_linked=False) -> tr.RoundTrip:
        return tr.RoundTrip(
            "x", 1, datetime.strptime(entry, "%m/%d %H:%M").replace(year=2026), 100,
            datetime.strptime(exit_, "%m/%d %H:%M").replace(year=2026), 110, "telegram", "auto_sell",
            entry_linked=entry_linked, exit_linked=exit_linked,
        )

    def test_counts_only_orders_after_journal_start(self) -> None:
        review = tr.TradeReview(date(2026, 9, 26), date(2026, 10, 25), "paper", journal_since=datetime(2026, 10, 19, 9, 0))
        review.trips = [
            self._trip("10/08 09:00", "10/14 12:00"),  # 저널 이전 매매
            self._trip("10/08 09:00", "10/21 10:00", exit_linked=True),  # 진입만 이전
            self._trip("10/19 12:00", "10/23 09:30", entry_linked=True, exit_linked=False),
        ]
        cov = tr.journal_coverage(review)
        self.assertEqual((cov.entry_linked, cov.entry_eligible), (1, 1))
        self.assertEqual((cov.exit_linked, cov.exit_eligible), (1, 2))
        self.assertEqual(cov.pre_journal_trips, 1)
        self.assertEqual(cov.linked_trips, 2)
        self.assertEqual(cov.eligible_trips, 2)

    def test_no_journal(self) -> None:
        review = tr.TradeReview(date(2026, 9, 26), date(2026, 10, 25), "paper")
        review.trips = [self._trip("10/08 09:00", "10/14 12:00")]
        cov = tr.journal_coverage(review)
        self.assertEqual((cov.eligible_trips, cov.pre_journal_trips), (0, 1))
        self.assertIn("주문 근거 기록 없음", tr.coverage_line(review))

    def test_line_text(self) -> None:
        review = tr.TradeReview(date(2026, 9, 26), date(2026, 10, 25), "paper", journal_since=datetime(2026, 10, 19, 9, 0))
        review.trips = [self._trip("10/08 09:00", "10/14 12:00"), self._trip("10/19 12:00", "10/23 09:30", entry_linked=True)]
        line = tr.coverage_line(review)
        self.assertIn("근거 연결 1/1건", line)
        self.assertIn("진입 1/1 · 청산 0/1", line)
        self.assertIn("10/19 저널 도입 이전 청산 1건", line)


class ExitEfficiencyTest(unittest.TestCase):
    def test_exit_category_line_has_win_rate_and_hold(self) -> None:
        trips = [
            tr.RoundTrip("a", 1, datetime(2026, 10, 1), 100, datetime(2026, 10, 3), 110, "telegram", "auto_sell"),
            tr.RoundTrip("b", 1, datetime(2026, 10, 1), 100, datetime(2026, 10, 5), 90, "telegram", "auto_sell"),
        ]
        line = tr.exit_category_line(1, "매도 진단 승인", trips)
        self.assertEqual(line, "1. 매도 진단 승인: 2건 · 승률 50% · 평균 +0.00% · +0원 · 평균 보유 3.0일")


class CodeAuditStateGetterTest(unittest.TestCase):
    def test_state_getters_not_reported_but_real_helpers_are(self) -> None:
        import tempfile
        from pathlib import Path

        from utils.code_audit import collect_code_facts

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "trading").mkdir()
            getter = "_running = False\ndef is_running() -> bool:\n    return _running\n"
            helper = "def _is_market_open():\n    return start <= now <= end\n"
            (root / "trading" / "a.py").write_text(getter + helper, encoding="utf-8")
            (root / "trading" / "b.py").write_text(getter + helper, encoding="utf-8")
            names = [d["name"] for d in collect_code_facts(root)["duplicate_helpers"]]
        self.assertNotIn("is_running", names)
        self.assertIn("_is_market_open", names)


class MarketHoursCommonTest(unittest.TestCase):
    def test_strategy_modules_use_common_market_hours(self) -> None:
        from trading import dead_cross, golden_cross, stoploss
        from utils import market_hours

        for module in (dead_cross, golden_cross, stoploss):
            self.assertIs(module.is_trading_session, market_hours.is_trading_session, module.__name__)
            self.assertFalse(hasattr(module, "_is_market_open"), module.__name__)


if __name__ == "__main__":
    unittest.main()
