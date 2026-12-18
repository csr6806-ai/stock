"""손익비 1:2 실질 RR·호가 역산·ATR·rr_strict.  python -m unittest tests.test_rr_levels"""

from __future__ import annotations

import unittest
from unittest import mock

from trading.entry_guard import (
    analyze_rr_levels,
    check_plan,
    format_rr_detail,
    net_rr,
    _max_entry_for_rr,
    _target_for_rr,
)
from trading.exit_policy import ExitPlan, check_exit_plan_rr


CFG = {
    "min_rr": 2.0,
    "rr_strict": True,
    "rr_cost_buffer_pct": 0.3,
    "rr_max_atr_mult": 4.0,
    "plan_max_premium_pct": 2.0,
    "near_miss_soften": True,
    "rr_near_miss": 0.2,
}


class NetRrTest(unittest.TestCase):
    def test_cost_buffer_lowers_rr(self) -> None:
        # price 50000, stop 47500 (-5%), target 55000 (+10%) → gross 2.0
        gross = (55000 - 50000) / (50000 - 47500)
        self.assertAlmostEqual(gross, 2.0, places=2)
        n = net_rr(50000, 47500, 55000, cost_buffer_pct=0.3)
        self.assertLess(n, 2.0)
        self.assertGreater(n, 1.7)

    def test_price_at_or_below_stop(self) -> None:
        self.assertEqual(net_rr(100, 100, 200, cost_buffer_pct=0.3), 0.0)


class InverseLevelsTest(unittest.TestCase):
    def test_max_entry_for_rr2_without_cost(self) -> None:
        # stop 47500, target 55000, min_rr=2, cost=0 → (55000+2*47500)/3 = 50000
        with mock.patch("trading.entry_guard.net_rr", side_effect=lambda p, s, t, cost_buffer_pct=0: (
            (t - p) / (p - s) if p > s else 0.0
        )):
            # use real net_rr with cost 0
            pass
        e = _max_entry_for_rr(47500, 55000, 2.0, cost_buffer_pct=0.0)
        self.assertLessEqual(e, 50000)
        self.assertGreaterEqual(e, 49900)  # KRX tick align near 50k
        self.assertGreaterEqual(net_rr(e, 47500, 55000, cost_buffer_pct=0.0), 2.0 - 1e-6)

    def test_target_for_rr2(self) -> None:
        # price 50000 stop 47500 → need target >= 50000 + 2*2500 = 55000 (cost 0)
        t = _target_for_rr(50000, 47500, 2.0, cost_buffer_pct=0.0)
        self.assertGreaterEqual(t, 55000)
        self.assertGreaterEqual(net_rr(50000, 47500, t, cost_buffer_pct=0.0), 2.0 - 1e-6)


class FeasibilityTest(unittest.TestCase):
    def test_atr_overshoot_blocks(self) -> None:
        # target +20% but atr 2% * 4 = 8% cap
        report = analyze_rr_levels(
            50000, 50000, 48000, 60000, atr_pct=2.0, cfg=CFG, code="005930", name="삼성전자"
        )
        self.assertFalse(report.feasible)
        self.assertIn("ATR", report.feasible_note)

    def test_feasible_within_atr(self) -> None:
        report = analyze_rr_levels(
            50000, 50000, 48000, 53000, atr_pct=3.0, cfg=CFG
        )
        self.assertTrue(report.feasible)


class CheckPlanStrictTest(unittest.TestCase):
    def test_rr_strict_blocks_near_miss(self) -> None:
        # net_rr slightly below 2.0 — would soft-pass if not strict
        plan = {"entry": 50000, "stop": 47500, "target": 54500}
        chk = check_plan(plan, 50000, CFG, atr_pct=5.0, code="X", name="테스트")
        self.assertFalse(chk.ok)
        self.assertFalse(chk.soft)
        self.assertIsNotNone(chk.rr_report)

    def test_rr_soft_when_not_strict(self) -> None:
        cfg = {**CFG, "rr_strict": False, "rr_cost_buffer_pct": 0.0}
        # gross/net = (54000-50000)/(50000-47500)=1.6 → within 2.0-0.2? 1.6 < 1.8 no
        # use target that gives ~1.85
        # (t-50000)/2500 = 1.85 → t-50000 = 4625 → t = 54625
        plan = {"entry": 50000, "stop": 47500, "target": 54625}
        chk = check_plan(plan, 50000, cfg, atr_pct=5.0)
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)

    def test_infeasible_always_blocks_even_if_not_strict(self) -> None:
        cfg = {**CFG, "rr_strict": False}
        plan = {"entry": 50000, "stop": 48000, "target": 60000}  # +20% vs atr cap 8%
        chk = check_plan(plan, 50000, cfg, atr_pct=2.0)
        self.assertFalse(chk.ok)

    def test_atr_soft_slack_auto_half(self) -> None:
        """LG엔솔류: 목표 +19.9% vs ATR×4=18% (+1.9%p) → 자동 ½ soft."""
        cfg = {
            **CFG,
            "auto_soften": True,
            "rr_hard_min": 0.8,
            "rr_atr_soft_slack_pct": 3.0,
            "rr_atr_hard_slack_pct": 10.0,
            "rr_cost_buffer_pct": 0.3,
        }
        # 361000 / 345500 / 433000 · atr≈4.5 → 4*4.5=18, target≈19.9
        plan = {"entry": 362000, "stop": 345500, "target": 433000}
        chk = check_plan(
            plan, 361000, cfg, atr_pct=4.5, auto=True, code="373220", name="LG에너지솔루션"
        )
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertEqual(chk.tag, "NEAR_MISS_ATR")
        self.assertIn("ATR", chk.detail)

    def test_atr_hard_overshoot_auto_releases(self) -> None:
        """자동: ATR 과대도 계획 필터 SKIP 하지 않고 ½ soft 해제."""
        cfg = {**CFG, "auto_soften": True, "rr_hard_min": 0.8}
        plan = {"entry": 50000, "stop": 48000, "target": 60000}  # +20% vs cap 8%
        chk = check_plan(plan, 50000, cfg, atr_pct=2.0, auto=True)
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertIn("계획차단해제", chk.detail)

    def test_atr_overshoot_manual_still_blocks(self) -> None:
        cfg = {**CFG, "auto_soften": True}
        plan = {"entry": 362000, "stop": 345500, "target": 433000}
        chk = check_plan(plan, 361000, cfg, atr_pct=4.5, auto=False)
        self.assertFalse(chk.ok)

    def test_format_rr_detail_shape(self) -> None:
        report = analyze_rr_levels(50000, 50000, 47500, 53800, atr_pct=3.0, cfg=CFG, name="테스트", code="000000")
        report.verdict = "block"
        text = format_rr_detail(report)
        self.assertIn("손익비 1:2", text)
        self.assertIn("가능 매수 상한가", text)
        self.assertIn("필요 목표가", text)
        self.assertIn("허용 손절가", text)


class ExitPlanRrTest(unittest.TestCase):
    def test_warn_when_exit_rr_low(self) -> None:
        plan = ExitPlan(entry=50000, stop=48000, hard_floor=46000, tp1=51000, tp2=52000, atr_pct=2.0, stop_pct=-4.0, atr_known=True)
        with mock.patch("utils.settings.get_entry_guard", return_value=CFG):
            ok, rr, msg = check_exit_plan_rr(plan)
        self.assertFalse(ok)
        self.assertIn("훼손", msg)

    def test_ok_when_exit_rr_enough(self) -> None:
        plan = ExitPlan(entry=50000, stop=47500, hard_floor=46000, tp1=54000, tp2=56000, atr_pct=2.0, stop_pct=-5.0, atr_known=True)
        with mock.patch("utils.settings.get_entry_guard", return_value={**CFG, "rr_cost_buffer_pct": 0.0}):
            ok, rr, msg = check_exit_plan_rr(plan)
        self.assertTrue(ok)


class SettingsFallbackTest(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_entry_guard

        eg = get_entry_guard()
        self.assertAlmostEqual(float(eg["min_rr"]), 2.0, places=2)
        self.assertTrue(eg["rr_strict"])
        self.assertAlmostEqual(float(eg["rr_cost_buffer_pct"]), 0.3, places=2)
        self.assertAlmostEqual(float(eg["rr_max_atr_mult"]), 4.0, places=2)


if __name__ == "__main__":
    unittest.main()
