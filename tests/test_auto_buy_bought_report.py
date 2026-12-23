"""당일 매수 종목을 SKIP·미주문으로 표시하지 않는다.

python -m unittest tests.test_auto_buy_bought_report
"""

from __future__ import annotations

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from trading.auto_buy import (
    AutoBuyResult,
    BuyCandidate,
    _rank_lines,
    already_bought_today,
    format_report,
    mark_filled_today,
    summarize_skips,
)
from trading.portfolio_manager import Portfolio
from trading.recm_scoring import ScaleIn


def _held(code: str = "207940", name: str = "삼성바이오로직스", step: int = 1) -> BuyCandidate:
    c = BuyCandidate(
        rank=1,
        code=code,
        name=name,
        score=87,
        sd_score=102,
        avg_value=100.0,
        stop=1_300_000,
        step=step,
        target_budget=19_899_001,
        chart_score=65,
    )
    c.scale_in = ScaleIn(kind="add", qty=1, avg_price=1_415_000, return_bp=98, weight_bp=142)
    c.held_qty = 1
    c.held_avg = 1_415_000
    c.skip = "당일 분할 매수 완료 — 다음 회차는 다음 거래일"
    return c


class BoughtTodayReportTest(unittest.TestCase):
    def test_same_day_fill_is_not_skip_or_unordered(self) -> None:
        text = "\n".join(_rank_lines(_held()))
        self.assertIn("[금일 1차 매수 · 추가 미주문]", text)
        self.assertIn("금일 1차 매수 완료, 이번 실행 추가 주문 없음", text)
        self.assertIn("* 금일 결과: 1차 매수 완료 · 이번 실행 추가 주문 없음", text)
        self.assertIn("다음 회차는 다음 거래일", text)
        self.assertIn("보유 1주", text)
        self.assertNotIn("[SKIP]", text)
        self.assertNotIn("[당일매수]", text)
        self.assertNotIn("* 미주문:", text)
        self.assertNotIn("2차 추가 매수", text)

    def test_real_skip_still_says_unordered(self) -> None:
        c = BuyCandidate(1, "285130", "SK케미칼", 69, 72, 100.0, 50_000, chart_score=70)
        c.skip = "진입 필터 차단 — 장 초반 10:30 전 당일 진입 5/5종목"
        text = "\n".join(_rank_lines(c))
        self.assertIn("[미주문]", text)
        self.assertIn("* 미주문: 이번 실행 주문 없음", text)
        self.assertIn("진입 필터 차단", text)
        self.assertNotIn("[당일매수]", text)
        self.assertNotIn("금일 1차 매수", text)

    def test_pending_fill_is_waiting_not_skip(self) -> None:
        c = _held()
        c.skip = "분할 주문 체결 대기 중 (체결 확인 후 다음 회차 진행)"
        text = "\n".join(_rank_lines(c))
        self.assertIn("[주문 접수 · 체결 대기]", text)
        self.assertIn("* 주문 상태: 접수됨 · 아직 체결 확인 전", text)
        self.assertNotIn("[SKIP]", text)
        self.assertNotIn("[미주문]", text)
        self.assertNotIn("* 미주문:", text)

    def test_skip_summary_excludes_same_day_buys(self) -> None:
        held = _held()
        blocked = BuyCandidate(2, "285130", "SK케미칼", 69, 72, 100.0, 50_000)
        blocked.skip = "진입 필터 차단 — 장 초반"
        summary = summarize_skips([held, blocked])
        self.assertIn("진입필터 1", summary)
        self.assertNotIn("분할매수", summary)

    def test_report_header_counts_same_day_buys(self) -> None:
        result = AutoBuyResult(
            budget=90_000_000,
            cond_seq="0",
            min_score=60,
            max_deposit_mode=True,
            run_at=datetime(2026, 12, 23, 10, 5),
            portfolio=Portfolio(90_000_000, 10_000_000, {}),
            ranked=[_held()],
        )
        with mock.patch("trading.auto_buy.market_panel_lines", return_value=[]), mock.patch(
            "utils.account.get_trading_mode_label", return_value="모의투자"
        ), mock.patch("trading.total_score.weights_text", return_value="차트50 수급50"):
            text = format_report(result)
        self.assertIn("오늘 산 종목은 추가 주문 없음", text)
        self.assertIn("금일 매수 후 추가 미주문 1", text)
        self.assertIn("[금일 1차 매수 · 추가 미주문]", text)
        self.assertNotIn("[SKIP]", text)
        self.assertNotIn("미주문 요약", text)

    def test_mark_filled_today_overrides_entry_filter_skip(self) -> None:
        c = BuyCandidate(1, "285130", "SK케미칼", 69, 72, 100.0, 50_000)
        c.skip = "진입 필터 차단 — 장 초반 10:30 전 당일 진입 5/5종목"
        state = SimpleNamespace(last_buy_day=datetime.now().strftime("%Y-%m-%d"), buy_step=1, target_budget=20_143_478)
        with mock.patch("trading.fractional_manager._today_buy_codes", return_value={"285130"}), mock.patch(
            "trading.auto_buy.fractional.snapshot", return_value={"285130": state}
        ):
            mark_filled_today([c])
        self.assertTrue(c.filled_today)
        self.assertTrue(already_bought_today(c))
        self.assertEqual(c.step, 1)
        text = "\n".join(_rank_lines(c))
        self.assertIn("[금일 1차 매수 · 추가 미주문]", text)
        self.assertNotIn("* 미주문:", text)
        self.assertNotIn("진입 필터 차단", text)

    def test_high_score_morning_buy_says_afternoon_is_next(self) -> None:
        c = _held()
        c.score = 71
        c.skip = "오전 분할 매수 완료 — 총점 70점 초과는 오후 1회 추가"
        text = "\n".join(_rank_lines(c))
        self.assertIn("[금일 1차 매수 · 추가 미주문]", text)
        self.assertIn("다음 회차는 오늘 오후", text)
        self.assertNotIn("다음 회차는 다음 거래일", text)


if __name__ == "__main__":
    unittest.main()
