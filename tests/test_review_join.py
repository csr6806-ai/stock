"""매매 복기 종목코드 조인 · 점수 구간·기여도 분석 · 체결 CSV 종목코드 열 · 로그 갱신.  python -m unittest tests.test_review_join"""

import csv
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import pandas as pd

from trading import signal_log, trade_journal, trade_log
from trading import trade_review as tr
from utils import trade_log_paths

OLD_HEADER = ["체결시간", "종목명", "매수매도", "가격", "수량", "전략", "남은주식수량"]


def _fill(day: str, hhmm: str, name: str, side: str, price: int, qty: int, strategy: str = "auto_buy", code: str = "") -> tr.Fill:
    return tr.Fill(datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M"), name, side, price, qty, strategy, code)


def _journal(day: str, hhmm: str, code: str, name: str, side: str, reason: str = "", **scores) -> dict:
    row = {"일시": f"{day} {hhmm}:00", "모드": "paper", "코드": code, "종목명": name, "구분": side,
           "수량": "", "전략": "auto_buy" if side == "buy" else "auto_stop", "사유": reason}
    row.update({k: str(v) for k, v in scores.items()})
    return row


def _write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


class CodeJoinTest(unittest.TestCase):
    def test_join_by_code_even_if_name_differs(self) -> None:
        fills = [
            _fill("2026-10-01", "09:10", "아모레퍼시픽홀딩스", "매수", 26000, 10, code="002790"),
            _fill("2026-10-02", "10:00", "아모레퍼시픽홀딩스", "매도", 27000, 10, "auto_stop", code="002790"),
        ]
        journal = [
            _journal("2026-10-01", "09:09", "A002790", "아모레G", "buy", "종합 82점 · 신규 진입",
                     종합=82, 수급=90, 차트=70, 섹터=50, 시황=40, 유동성=60, 재료=50),
            _journal("2026-10-02", "09:59", "002790", "아모레G", "sell", "1차 익절 · 현재가 27,000원"),
        ]
        review = tr.build_round_trips(fills, journal, "paper", date(2026, 10, 1))
        (trip,) = review.trips
        self.assertEqual(trip.code, "002790")
        self.assertEqual(trip.entry_reason, "종합 82점 · 신규 진입")
        self.assertEqual(trip.exit_reason, "1차 익절 · 현재가 27,000원")
        self.assertEqual(trip.entry_scores["수급"], 90.0)
        self.assertEqual(trip.entry_scores["종합"], 82.0)
        self.assertEqual(review.unknown_codes, 0)

    def test_same_name_different_code_not_mixed(self) -> None:
        fills = [
            _fill("2026-10-01", "09:10", "동명종목", "매수", 1000, 5, code="111111"),
            _fill("2026-10-01", "09:20", "동명종목", "매수", 2000, 5, code="222222"),
            _fill("2026-10-02", "10:00", "동명종목", "매도", 2200, 5, "trst", code="222222"),
        ]
        review = tr.build_round_trips(fills, [], "paper", date(2026, 10, 1))
        (trip,) = review.trips
        self.assertEqual((trip.code, trip.entry_price), ("222222", 2000))
        self.assertEqual(review.open_names, {"동명종목": 5})

    def test_no_sell_quantity_lost(self) -> None:
        fills = [
            _fill("2026-10-01", "09:00", "A", "매수", 100, 10, code="000001"),
            _fill("2026-10-01", "09:01", "B", "매수", 200, 4),
            _fill("2026-10-02", "09:00", "A", "매도", 110, 3, "trst", code="000001"),
            _fill("2026-10-02", "09:01", "B", "매도", 190, 4, "stls_손절"),
            _fill("2026-10-03", "09:00", "A", "매도", 120, 7, "trst", code="000001"),
        ]
        review = tr.build_round_trips(fills, [], "paper", date(2026, 10, 1))
        self.assertEqual(sum(t.qty for t in review.trips), 3 + 4 + 7)
        self.assertEqual((review.unmatched_sells, review.open_names), (0, {}))


class LegacyLogTest(unittest.TestCase):
    """종목코드 열이 없는 예전 체결 CSV — 이름으로 코드를 보완하고, 못 찾으면 Unknown 으로 이름끼리 짝짓는다."""

    def test_old_csv_without_code_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(trade_log_paths, "_LOG_DIR", Path(tmp)):
            _write_csv(Path(tmp) / "20261001_paper.csv", OLD_HEADER, [
                ["2026-10-01 09:10:00", "카카오", "매수", "40000", "10", "auto_buy", "10"],
                ["2026-10-01 09:20:00", "NAVER", "매수", "200000", "2", "telegram", "2"],
            ])
            _write_csv(Path(tmp) / "20261002_paper.csv", OLD_HEADER, [
                ["2026-10-02 10:00:00", "카카오", "매도", "42000", "10", "auto_stop", "0"],
                ["2026-10-02 11:00:00", "NAVER", "매도", "190000", "2", "telegram", "0"],
            ])
            fills, bad, _ = tr.load_fills(date(2026, 10, 1), date(2026, 10, 2), "paper")
        self.assertEqual(bad, 0)
        self.assertEqual({f.code for f in fills}, {""})
        journal = [_journal("2026-10-01", "09:09", "035720", "카카오", "buy", "종합 75점 · 신규 진입", 종합=75, 수급=80)]
        review = tr.build_round_trips(fills, journal, "paper", date(2026, 10, 1))
        trips = {t.name: t for t in review.trips}
        self.assertEqual(len(review.trips), 2)
        self.assertEqual(trips["카카오"].code, "035720")
        self.assertEqual(trips["카카오"].entry_scores, {"종합": 75.0, "수급": 80.0})
        self.assertEqual(trips["NAVER"].code, tr.UNKNOWN_CODE)
        self.assertEqual(review.unknown_codes, 1)
        self.assertIn("코드 미확인(Unknown) 1건", "\n".join(tr.format_score_analysis(review)))

    def test_old_buy_row_matches_new_sell_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(trade_log_paths, "_LOG_DIR", Path(tmp)):
            _write_csv(Path(tmp) / "20261001_paper.csv", OLD_HEADER, [
                ["2026-10-01 09:10:00", "카카오뱅크", "매수", "20000", "5", "auto_buy", "5"],
            ])
            _write_csv(Path(tmp) / "20261002_paper.csv", list(trade_log._CSV_HEADER), [
                ["2026-10-02 10:00:00", "카카오뱅크", "매도", "21000", "5", "trst", "0", "323410"],
            ])
            fills, _, _ = tr.load_fills(date(2026, 10, 1), date(2026, 10, 2), "paper")
        review = tr.build_round_trips(fills, [], "paper", date(2026, 10, 1))
        (trip,) = review.trips
        self.assertEqual((trip.code, trip.qty, review.unmatched_sells, review.unknown_codes), ("323410", 5, 0, 0))

    def test_reason_only_journal_gives_total(self) -> None:
        row = _journal("2026-10-01", "09:00", "005930", "삼성전자", "buy", "종합 72점 · 신규 진입 (본점70)")
        self.assertEqual(tr.journal_scores(row), {"종합": 72.0})


class ScoreAnalysisTest(unittest.TestCase):
    @staticmethod
    def _trip(pct: float, **scores) -> tr.RoundTrip:
        return tr.RoundTrip("x", 10, datetime(2026, 10, 1), 100, datetime(2026, 10, 2), round(100 * (1 + pct / 100)),
                            "auto_buy", "trst", entry_scores={k: float(v) for k, v in scores.items()})

    def test_buckets_and_correlation(self) -> None:
        trips = [
            self._trip(5, 종합=85, 수급=90, 차트=50),
            self._trip(-2, 종합=82, 수급=60, 차트=50),
            self._trip(3, 종합=70, 수급=80, 차트=50),
            self._trip(-4, 종합=65, 수급=40, 차트=50),
            self._trip(1),  # 점수 기록 없는 진입 (수동 주문 등)
        ]
        a = tr.analyze_scores(trips)
        self.assertEqual(len(a.scored), 4)
        buckets = dict(a.buckets)
        self.assertEqual((buckets["80+"].n, buckets["80+"].win_rate), (2, 50.0))
        self.assertEqual(buckets["60~79"].n, 2)
        self.assertIsNone(buckets["60 미만"])
        supply, n = a.contributions["수급"]
        self.assertEqual(n, 4)
        self.assertGreater(supply, 0.9)
        self.assertIsNone(a.contributions["차트"][0])  # 점수가 모두 같음
        self.assertIsNone(a.contributions["섹터"][0])  # 기록 없음

    def test_correlation_needs_samples(self) -> None:
        self.assertIsNone(tr.correlation([1, 2], [1, 2]))
        self.assertAlmostEqual(tr.correlation([1, 2, 3], [2, 4, 6]), 1.0)

    def test_report_format(self) -> None:
        trips = [self._trip(5, 종합=85, 수급=90, 차트=40), self._trip(-2, 종합=81, 수급=60, 차트=70),
                 self._trip(3, 종합=86, 수급=80, 차트=60)]
        review = tr.TradeReview(date(2026, 10, 1), date(2026, 10, 30), "paper", trips)
        text = "\n".join(tr.format_score_analysis(review))
        self.assertIn("[1] 전략별 성과 분석", text)
        self.assertIn("* 종합점수 80+ : 승률 67% / 수익률 +2.00%", text)
        self.assertIn("[1] 항목별 수익 상관계수", text)
        self.assertIn("- 수급: +", text)
        self.assertIn("- 차트: -", text)
        self.assertIn("참고용으로만 활용", text)
        self.assertIn("====================\n> 데이터 근거: logs/journal/order_journal.csv 기반", text)

    def test_report_without_scores(self) -> None:
        review = tr.TradeReview(date(2026, 10, 1), date(2026, 10, 30), "paper", [self._trip(1)])
        text = "\n".join(tr.format_score_analysis(review))
        self.assertIn("진입 점수가 기록된 청산이 아직 없습니다", text)
        self.assertIn("점수 연결 0/1건", text)


class TradeLogCodeColumnTest(unittest.TestCase):
    def test_fill_writes_code_and_migrates_old_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(trade_log_paths, "_LOG_DIR", Path(tmp)), \
                mock.patch("utils.session.get_trading_mode", return_value="paper"), \
                mock.patch("utils.session.get_host_url", return_value=None), \
                mock.patch.object(trade_log, "_today_key", return_value="20261019"), \
                mock.patch.object(trade_log, "get_trading_mode_label", return_value="모의투자"):
            path = Path(tmp) / "20261019_paper.csv"
            _write_csv(path, OLD_HEADER, [["2026-10-19 09:00:00", "카카오", "매수", "40000", "1", "auto_buy", "1"]])
            with path.open("a", encoding="utf-8-sig", newline="") as f:
                f.write("# --- 장마감정리 테스트\n")
            trade_log._header_checked.discard(path)
            trade_log.record_fill_from_holdings(trade_log.HoldingFill("A035720", "카카오", "매도", 1, 0))
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
            trade_log._header_checked.discard(path)
        self.assertEqual(rows[0], list(trade_log._CSV_HEADER))
        self.assertEqual(rows[1][-1], "")  # 예전 행은 종목코드 빈 칸
        self.assertEqual(rows[2][0], "# --- 장마감정리 테스트")
        self.assertEqual((rows[3][1], rows[3][2], rows[3][-1]), ("카카오", "매도", "035720"))


class JournalScoreColumnsTest(unittest.TestCase):
    def test_scores_written_and_old_header_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "j.csv"
            _write_csv(path, ["일시", "모드", "코드", "종목명", "구분", "수량", "전략", "사유"],
                       [["2026-10-01 09:00:00", "paper", "005930", "삼성전자", "buy", "1", "telegram", ""]])
            br = mock.Mock(total=81, supply_100=90, chart_100=70, sector_100=55, market_100=40, liquidity_100=60, event_100=50)
            with mock.patch.object(trade_journal, "JOURNAL_PATH", path):
                trade_journal.record_order_reason("035720", "buy", 3, "auto_buy", "종합 81점", "카카오",
                                                  mode="paper", scores=trade_journal.score_columns(br))
                rows = trade_journal.load_journal()
        self.assertEqual(list(rows[0].keys()), trade_journal.FIELDS)
        self.assertEqual(rows[0]["수급"], "")
        self.assertEqual({k: rows[1][k] for k in ("종합", "수급", "차트", "섹터", "시황", "유동성", "재료")},
                         {"종합": "81", "수급": "90", "차트": "70", "섹터": "55", "시황": "40", "유동성": "60", "재료": "50"})


class SignalLogUpdateTest(unittest.TestCase):
    def test_rows_added_during_update_are_kept_and_written_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "signal_log.csv"
            yesterday = f"{date.today() - timedelta(days=1):%Y%m%d}"
            signal_log._write([
                {**signal_log._base_row("recmtotal", "A", "A", 1000, 75), "date": yesterday},
                {**signal_log._base_row("recmtotal", "B", "B", 2000, 60), "date": yesterday},
            ], path)
            dates = [f"{date.today() - timedelta(days=1) + timedelta(days=i):%Y%m%d}" for i in range(30)]

            def closes(host, code, min_rows):
                if code == "A":  # 갱신 도중 다른 스레드가 새 기록을 추가한 상황
                    signal_log._append([signal_log._base_row("watch", "C", "C", 500, 80)], path)
                base = 1000 if code == "A" else 2000
                return pd.DataFrame({"date": dates, "close": [base + 10 * i for i in range(30)]})

            writes = []
            real_write = __import__("trading.recm_log", fromlist=["write_frame"]).write_frame
            with mock.patch("trading.recm_log.daily_closes", side_effect=closes), \
                    mock.patch("trading.recm_scoring.intraday_volume_factor", return_value=1.0), \
                    mock.patch("trading.recm_log.write_frame", side_effect=lambda *a: (writes.append(1), real_write(*a))), \
                    mock.patch.object(signal_log, "_API_SLEEP_SEC", 0):
                filled, still = signal_log.update_forward_returns("host", path=path)
            rows = {r["code"]: r for r in signal_log.load_signals(path)}
        self.assertEqual((filled, len(writes)), (6, 1))
        self.assertEqual(rows["A"]["ret5"], f"{(1050 / 1000 - 1) * 100:.2f}")
        self.assertEqual(rows["B"]["ret20"], f"{(2200 / 2000 - 1) * 100:.2f}")
        self.assertIn("C", rows)
        self.assertEqual(rows["C"]["ret5"], "")
        self.assertEqual(still, 1)

    def test_append_does_not_rewrite_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "signal_log.csv"
            signal_log._append([signal_log._base_row("recmtotal", "A", "A", 1000, 75)], path)
            with mock.patch.object(signal_log, "_write") as full_write:
                added = signal_log._append([signal_log._base_row("recmtotal", "B", "B", 1000, 70),
                                            signal_log._base_row("recmtotal", "B", "B", 1000, 70)], path)
            self.assertEqual(added, 1)
            full_write.assert_not_called()
            self.assertEqual([r["code"] for r in signal_log.load_signals(path)], ["A", "B"])


if __name__ == "__main__":
    unittest.main()
