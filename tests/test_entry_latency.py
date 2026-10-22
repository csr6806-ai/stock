"""복기 [5] 진입 지연 분석 — signal_log(신호) × order_journal(주문) 종목코드·날짜 매칭 · 지연 시간 · Score Drift · 데이터셋.
python -m unittest tests.test_entry_latency"""

import csv
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from trading import signal_log
from trading import trade_review as tr


def _sig(hhmm: str, total, *, code="005930", day="20261020", source="auto_buy", entry=10000, supply=70, chart=60, aux=50):
    return {"date": day, "time": hhmm, "source": source, "code": code, "name": "삼성전자", "entry": str(entry),
            "total": "" if total is None else str(total), "supply": str(supply), "chart": str(chart), "aux": str(aux),
            "action": "", "account": "", "note": "", "pnl_pct": "", "weight": ""}


def _trip(entry_hhmmss="09:40:00", *, order_hhmmss=None, price=10300, exit_price=10600, code="005930", scores=None):
    entry = datetime.strptime(f"2026-10-20 {entry_hhmmss}", "%Y-%m-%d %H:%M:%S")
    order = datetime.strptime(f"2026-10-20 {order_hhmmss}", "%Y-%m-%d %H:%M:%S") if order_hhmmss else None
    return tr.RoundTrip("삼성전자", 10, entry, price, datetime(2026, 10, 22, 10), exit_price, "auto_buy", "trst",
                        code=code, entry_scores=dict(scores or {}), entry_order_time=order)


class SignalTimeTest(unittest.TestCase):
    def test_parse_minute_and_second_formats(self) -> None:
        self.assertEqual(tr.signal_time(_sig("09:30", 70)), datetime(2026, 10, 20, 9, 30))
        self.assertEqual(tr.signal_time(_sig("09:30:41", 70)), datetime(2026, 10, 20, 9, 30, 41))
        self.assertIsNone(tr.signal_time(_sig("", 70)))
        self.assertIsNone(tr.signal_time({**_sig("09:30", 70), "date": "2026-10-20"}))

    def test_signal_log_records_seconds(self) -> None:
        row = signal_log._base_row("auto_buy", "005930", "삼성전자", 10000, 70)
        self.assertRegex(row["time"], r"^\d{2}:\d{2}:\d{2}$")


class MatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.signals = [
            _sig("09:00", 55, source="recmtotal"),  # 기준 미달 → 신호 아님
            _sig("09:20", 72, source="recmtotal", entry=10000),  # 첫 신호
            _sig("09:35", 66, source="watch", entry=10200),  # 주문 직전 최신 점수
            _sig("09:50", 80, source="watch"),  # 주문 뒤
            _sig("09:10", 90, code="000660"),  # 다른 종목
            _sig("09:10", 90, day="20261019"),  # 다른 날
            _sig("09:10", 90, source="auto_sell"),  # 매도 판단 점수는 신호 아님
        ]
        self.index = tr.signal_index(self.signals)

    def test_first_qualifying_signal_same_day_and_code(self) -> None:
        lat = tr.entry_latency(_trip(order_hhmmss="09:40:30"), self.index, min_score=60)
        self.assertEqual(lat.signal_time, datetime(2026, 10, 20, 9, 20))
        self.assertEqual((lat.signal_source, lat.signal_score, lat.signal_price), ("recmtotal", 72.0, 10000.0))
        self.assertEqual(lat.order_basis, tr.ORDER_BASIS_JOURNAL)
        self.assertEqual(lat.latency_sec, 20 * 60 + 30)
        self.assertEqual(lat.order_score, 66.0)  # 주문 근거에 점수가 없으면 주문 직전 최신 신호 점수
        self.assertEqual(lat.score_drift, -6.0)
        self.assertEqual((lat.signal_supply, lat.signal_chart, lat.signal_aux), (70.0, 60.0, 50.0))

    def test_journal_score_wins_and_fill_time_fallback(self) -> None:
        trip = _trip("09:41:00", scores={"종합": 61})
        lat = tr.entry_latency(trip, self.index, min_score=60)
        self.assertEqual(lat.order_basis, tr.ORDER_BASIS_FILL)
        self.assertEqual(lat.order_time, datetime(2026, 10, 20, 9, 41))
        self.assertEqual((lat.order_score, lat.score_drift), (61.0, -11.0))
        self.assertIsNone(trip.price_drift_pct)  # 아직 attach 전
        trip.latency = lat
        self.assertAlmostEqual(trip.price_drift_pct, 3.0)

    def test_signal_recorded_just_after_order_within_tolerance(self) -> None:
        index = tr.signal_index([_sig("09:40:20", 70)])
        lat = tr.entry_latency(_trip(order_hhmmss="09:40:00"), index, min_score=60)
        self.assertEqual(lat.latency_sec, 0)
        self.assertIsNone(tr.entry_latency(_trip(order_hhmmss="09:38:00"), index, min_score=60))

    def test_no_signal_unknown_code(self) -> None:
        self.assertIsNone(tr.entry_latency(_trip(order_hhmmss="09:10:00"), self.index, min_score=60))
        self.assertIsNone(tr.entry_latency(_trip(code=tr.UNKNOWN_CODE), self.index, min_score=60))

    def test_buckets(self) -> None:
        self.assertEqual([tr.latency_bucket(s) for s in (0, 60, 61, 300, 301, 600, 601)],
                         ["1분 이내", "1분 이내", "1~5분", "1~5분", "5~10분", "5~10분", "10분 초과"])


class BuildRoundTripsOrderTimeTest(unittest.TestCase):
    def test_entry_order_time_from_journal(self) -> None:
        fills = [
            tr.Fill(datetime(2026, 10, 20, 9, 42), "삼성전자", "매수", 10300, 10, "auto_buy", "005930"),
            tr.Fill(datetime(2026, 10, 22, 10, 0), "삼성전자", "매도", 10600, 10, "trst", "005930"),
        ]
        journal = [{"일시": "2026-10-20 09:40:30", "모드": "paper", "코드": "005930", "종목명": "삼성전자", "구분": "buy",
                    "수량": "10", "전략": "auto_buy", "사유": "종합 66점", "종합": "66"}]
        trip = tr.build_round_trips(fills, journal, "paper", date(2026, 10, 1)).trips[0]
        self.assertEqual(trip.entry_order_time, datetime(2026, 10, 20, 9, 40, 30))
        trip_no_journal = tr.build_round_trips(fills, [], "paper", date(2026, 10, 1)).trips[0]
        self.assertIsNone(trip_no_journal.entry_order_time)


class ReportTest(unittest.TestCase):
    def _review(self) -> tr.TradeReview:
        trips = [
            _trip(order_hhmmss="09:20:40", price=10050, exit_price=10500),  # 40초 · 수익
            _trip(order_hhmmss="09:23:00", price=10100, exit_price=10300),  # 3분 · 수익
            _trip(order_hhmmss="09:40:00", price=10400, exit_price=9800),  # 20분 · 손실 · 추격(+4%)
            _trip(order_hhmmss="09:45:00", price=10500, exit_price=9900, scores={"종합": 60}),  # 25분 · 점수 하락 진입
            _trip(order_hhmmss="09:05:00", code="035720"),  # 신호 없음
        ]
        return tr.TradeReview(date(2026, 10, 20), date(2026, 10, 22), "paper", trips)

    def test_section_5(self) -> None:
        review = self._review()
        signals = [_sig("09:20", 72, entry=10000), _sig("09:05", 40, code="035720")]
        self.assertEqual(tr.attach_entry_latency(review, signals, min_score=60), 4)
        text = "\n".join(tr.entry_latency_lines(review))
        self.assertIn("[5] 진입 지연 분석", text)
        self.assertIn("* 연결: 4/5건 (신호 없는 진입 1건)", text)
        self.assertIn("- 1분 이내: 1건 · 승률 100%", text)
        self.assertIn("- 1~5분: 1건 · 승률 100%", text)
        self.assertIn("- 10분 초과: 2건 · 승률 0%", text)
        self.assertNotIn("- 5~10분", text)
        self.assertIn("[Score Drift 구간별]", text)
        self.assertIn("- 하락 (-3점 이하): 1건", text)
        self.assertIn("[진입가 괴리] (신호 시점 가격 대비 진입가)", text)
        self.assertIn("- 추격 (+2% 이상): 2건 · 승률 0%", text)
        self.assertIn("* 지연 시간-수익률 상관계수:", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")

    def test_full_report_contains_section_5_and_uses_settings_min_score(self) -> None:
        review = self._review()
        signals = [_sig("09:20", 72, entry=10000)]
        with mock.patch("utils.settings.get_auto_buy_settings", return_value={"min_score": 75}):
            text = tr.format_review_report(review, signals)
        self.assertIn("[5] 진입 지연 분석", text)
        self.assertIn("* 연결: 0/5건", text)  # 72점 < 기준 75점 → 신호 아님
        self.assertIn("기준 75점", text)

    def test_section_without_trips(self) -> None:
        review = tr.TradeReview(date(2026, 10, 20), date(2026, 10, 22), "paper", [])
        tr.attach_entry_latency(review, [], min_score=60)
        self.assertIn("> 기간 안에 청산된 매매가 없습니다", "\n".join(tr.entry_latency_lines(review)))


class DatasetTest(unittest.TestCase):
    def test_export_upserts_rows(self) -> None:
        review = ReportTest()._review()
        tr.attach_entry_latency(review, [_sig("09:20", 72, entry=10000)], min_score=60)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "entry_latency.csv"
            self.assertEqual(tr.export_latency_dataset(review, path), 4)
            self.assertEqual(tr.export_latency_dataset(review, path), 4)
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["entry_latency.csv"])
        self.assertEqual(len(rows), 4)
        first = min(rows, key=lambda r: int(r["latency_sec"]))
        self.assertEqual((first["latency_sec"], first["signal_score"], first["order_basis"]), ("40", "72.0", tr.ORDER_BASIS_JOURNAL))
        self.assertEqual(first["pnl_pct"], f"{(10500 / 10050 - 1) * 100:.2f}")
        self.assertIn("signal_supply", rows[0])


if __name__ == "__main__":
    unittest.main()
