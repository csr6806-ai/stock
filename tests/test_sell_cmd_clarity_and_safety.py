"""sell_cmd 진단 제목·본문 분리, HTML 이스케이프, 아이콘 범위 방어."""

from __future__ import annotations

import re
import unittest
from datetime import datetime
from unittest import mock

from telegram.commands import sell_cmd
from trading.auto_sell import DiagnosisResult, Holding
from trading.fractional_manager import SellPlan
from trading.recm_sell_scoring import SellOpportunity
from trading.sell_signal import SellSignal

_EMOJI = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002700-\U000027BF"
    "\U00002600-\U000026FF"
    "]"
)


def _opp(**kwargs) -> SellOpportunity:
    base = dict(code="036460", name="한국가스공사", price=37300, avg_price=36800)
    base.update(kwargs)
    return SellOpportunity(**base)


def _profit(points: int = 40) -> SellSignal:
    return SellSignal(
        key="resist",
        track="profit",
        icon="",
        tag="저항",
        points=points,
        max_points=40,
        text="볼린저밴드 상단 터치",
        check="터치",
    )


def _holding(qty: int = 69) -> Holding:
    return Holding("036460", "한국가스공사", qty, 37300, 36800)


def _plan(**kwargs) -> SellPlan:
    data = dict(qty=0, step_from=1, step_to=1, base_qty=104, held_qty=69, target=1)
    data.update(kwargs)
    return SellPlan(**data)


class SellCmdClarityTests(unittest.TestCase):
    def test_safe_html_escapes_and_clamps(self):
        raw = "<b>일정 & 공시</b>\x00" + ("가" * 400)
        out = sell_cmd._safe_html(raw)
        self.assertIn("&lt;b&gt;일정 &amp; 공시&lt;/b&gt;", out)
        self.assertNotIn("\x00", out)
        self.assertTrue(out.endswith("..."))
        self.assertLessEqual(len(sell_cmd._safe_html("가" * 400).replace("...", "")), 297)

    def test_safe_icon_out_of_range(self):
        self.assertEqual(sell_cmd._safe_icon(1), "[1/3]")
        self.assertEqual(sell_cmd._safe_icon(99), "[99/3]")
        self.assertEqual(sell_cmd._safe_icon("x"), "[0/3]")

    def test_satisfied_title_not_pending(self):
        opp = _opp(event_exit="기타 일정 12/23 D-Day", event_exit_thirds=1, profit=[_profit(40)])
        with mock.patch.object(sell_cmd.auto_sell, "plan_for", return_value=_plan()):
            block = sell_cmd._stock_block(_holding(69), opp)
        self.assertIn("[유지·달성] 추가 매도 없음", block)
        self.assertNotIn("매도예정", block)
        self.assertIn("이번 회차 조치: 추가 매도 없음", block)
        self.assertIn("누적 진행률: 1/3 매도 완료", block)
        self.assertIn("기준 104주 중 35주 기매도", block)
        self.assertIn("목표 비중이 2/3", block)

    def test_pending_title_qty_and_remainder(self):
        opp = _opp(event_exit="재료", event_exit_thirds=1, profit=[_profit(40)])
        plan = _plan(qty=35, step_from=0, step_to=1, base_qty=104, held_qty=104, target=1)
        with mock.patch.object(sell_cmd.auto_sell, "plan_for", return_value=plan):
            block = sell_cmd._stock_block(_holding(104), opp)
        self.assertIn("[매도예정] 추가 35주 매도", block)
        self.assertIn("0/3-&gt;1/3", block)
        self.assertIn("35주 추가 매도 예정", block)
        self.assertIn("잔량 69주 예상", block)

    def test_blocked_title(self):
        opp = _opp(event_exit="재료", event_exit_thirds=1, profit=[_profit(40)])
        with mock.patch.object(sell_cmd.auto_sell, "plan_for", return_value=_plan(qty=35, held_qty=104)):
            block = sell_cmd._stock_block(_holding(104), opp, blocked="매도예산게이트")
        self.assertIn("[보류]", block)
        self.assertIn("매도 보류 (매도예산게이트)", block)

    def test_event_exit_html_escaped(self):
        opp = _opp(event_exit="<b>일정 & 공시</b>", event_exit_thirds=1, profit=[_profit(40)])
        with mock.patch.object(sell_cmd.auto_sell, "plan_for", return_value=_plan(qty=10, held_qty=104)):
            block = sell_cmd._stock_block(_holding(104), opp)
        self.assertIn("&lt;b&gt;일정 &amp; 공시&lt;/b&gt;", block)
        self.assertNotIn("<b>일정", block)

    def test_supply_conflict_note(self):
        opp = _opp(
            event_exit="기타 일정",
            event_exit_thirds=1,
            supply_line="5일 +135억 · 60일 +745억",
        )
        with mock.patch.object(sell_cmd.auto_sell, "plan_for", return_value=_plan()):
            block = sell_cmd._stock_block(_holding(69), opp)
        self.assertIn("위험 0점 및 수급 양호", block)
        self.assertIn("최소 1/3 목표", block)

    def test_conflict_omitted_without_supply_numbers(self):
        opp = _opp(event_exit="기타 일정", event_exit_thirds=1, supply_line="외인+기관 누적")
        with mock.patch.object(sell_cmd.auto_sell, "plan_for", return_value=_plan()):
            block = sell_cmd._stock_block(_holding(69), opp)
        self.assertNotIn("수급 양호", block)

    def test_bad_plan_does_not_crash(self):
        opp = _opp(event_exit="재료", event_exit_thirds=1)
        bad = _plan(qty=0, base_qty=0, held_qty=10)
        with mock.patch.object(sell_cmd.auto_sell, "plan_for", return_value=bad):
            block = sell_cmd._stock_block(_holding(10), opp)
        self.assertIn("비중 축소", block)

    def test_format_diagnosis_counts_and_mask(self):
        pending_opp = _opp(code="005930", name="삼성전자", event_exit="재료", event_exit_thirds=1, profit=[_profit()])
        hold_opp = _opp(event_exit="재료", event_exit_thirds=1, profit=[_profit()])
        blocked_opp = _opp(code="000660", name="SK하이닉스", event_exit="재료", event_exit_thirds=1, profit=[_profit()])
        err = SellOpportunity(code="123456", name="오류종목", error="계좌 1234567890 Bearer abc.def 실패")
        result = DiagnosisResult(
            items=[
                (_holding(104), hold_opp),
                (Holding("005930", "삼성전자", 10, 70000, 69000), pending_opp),
                (Holding("000660", "SK하이닉스", 8, 100000, 99000), blocked_opp),
                (Holding("123456", "오류종목", 1, 1000, 1000), err),
            ],
            blocked={"000660": "매도예산게이트"},
            satisfied={"036460"},
            run_at=datetime(2026, 12, 23, 13, 40),
        )

        def fake_plan(h, opp):
            if h.code == "036460":
                return _plan()
            return _plan(qty=3, step_from=0, step_to=1, base_qty=h.qty, held_qty=h.qty, target=1)

        with (
            mock.patch.object(sell_cmd, "market_panel_html", return_value=""),
            mock.patch("utils.account.get_trading_mode_label", return_value="모의"),
            mock.patch.object(sell_cmd.auto_sell, "plan_for", side_effect=fake_plan),
        ):
            blocks = sell_cmd.format_diagnosis(result)
        text = "\n".join(blocks)
        self.assertIn("매도 예정 1종목 / 보류 1종목 / 기달성·유지 1종목", text)
        self.assertIn("[매도 예정]", text)
        self.assertIn("[보류]", text)
        self.assertIn("[기달성·유지]", text)
        self.assertIn("***", text)
        self.assertNotIn("1234567890", text)
        self.assertNotIn("Bearer abc.def", text)
        self.assertIsNone(_EMOJI.search(text))


if __name__ == "__main__":
    unittest.main()
