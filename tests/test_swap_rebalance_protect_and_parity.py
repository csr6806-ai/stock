"""교체 보호 복구 · inf 차단 · 국면 등식 · 섹터 미확인 차단.
python -m unittest tests.test_swap_rebalance_protect_and_parity
"""

from __future__ import annotations

import unittest
from unittest import mock

from trading import swap_rebalance as sr
from trading.recm_sell_scoring import TRIGGER

_CFG = {
    "rebalance_enabled": True,
    "rebalance_min_excess_pct": 2.0,
    "rebalance_min_score_diff": 10,
    "rebalance_protect_score": 60,
    "rebalance_cost_score_mult": 10.0,
    "rebalance_block_same_sector_swap": True,
    "rebalance_max_swaps_per_run": 2,
    "rebalance_min_hold_bdays": 1,
    "rebalance_regime_diff_adj": {"bull": -2.0, "sideways": 0.0, "bear": 2.0, "panic": 999.0},
    "rebalance_pause_in_panic": True,
    "rebalance_optimize_net_gain": True,
    "rebalance_min_net_gain_pts": 0.0,
    "rebalance_protect_override_margin": 15.0,
    "rebalance_force_excess_pct": 5.0,
    "rebalance_block_unknown_sector_on_excess": True,
}


class ProtectAndParityTest(unittest.TestCase):
    def test_normal_candidate_keeps_quality_and_new_hold(self) -> None:
        quality = sr.HeldRow("Q", "우량", sell_score=TRIGGER, held_score=68, held_bdays=5)
        fresh = sr.HeldRow("N", "신규", sell_score=TRIGGER, held_score=40, held_bdays=0)
        buys = [sr.BuyRow("B1", "후보", buy_score=90)]
        with mock.patch("trading.swap_rebalance._roundtrip_cost_pct", return_value=0.0):
            q_plan = sr.propose_rebalance_swaps([quality], buys, cfg=dict(_CFG))
            n_plan = sr.propose_rebalance_swaps([fresh], buys, cfg=dict(_CFG))
        self.assertEqual(q_plan.pairs, [])
        self.assertIn("보호", q_plan.skipped)
        self.assertEqual(n_plan.pairs, [])
        self.assertIn("신규 보유 유예", n_plan.skipped)

    def test_urgent_sell_and_severe_excess_bypass_protection(self) -> None:
        urgent = sr.HeldRow("U", "긴급", sell_score=TRIGGER + 15, held_score=80, held_bdays=0)
        excess = sr.HeldRow(
            "E", "과밀", sell_score=40, held_score=80, held_bdays=0, sector_excess_pct=5.0, sector="반도체"
        )
        buys = [sr.BuyRow("B1", "후보", buy_score=95, sector="바이오")]
        with mock.patch("trading.swap_rebalance._roundtrip_cost_pct", return_value=0.0):
            u_plan = sr.propose_rebalance_swaps([urgent], buys, cfg=dict(_CFG))
            e_plan = sr.propose_rebalance_swaps([excess], buys, cfg=dict(_CFG))
        self.assertEqual(len(u_plan.pairs), 1)
        self.assertEqual(len(e_plan.pairs), 1)

    def test_safe_float_rejects_inf(self) -> None:
        self.assertEqual(sr._safe_float(float("inf"), 0.0), 0.0)
        self.assertEqual(sr._safe_float(float("-inf"), 0.0), 0.0)

    def test_regime_adj_appears_in_reason_and_report(self) -> None:
        held = sr.HeldRow("H", "보유", sell_score=TRIGGER + 15, held_score=50, held_bdays=5)
        buys = [sr.BuyRow("B", "후보", buy_score=90)]
        with mock.patch("trading.swap_rebalance._roundtrip_cost_pct", return_value=0.25), mock.patch(
            "trading.swap_rebalance.get_portfolio_risk", return_value=dict(_CFG)
        ):
            plan = sr.propose_rebalance_swaps([held], buys, cfg=dict(_CFG), regime_label="BEAR")
            text = sr.format_swap_plan_report(plan)
        self.assertEqual(len(plan.pairs), 1)
        self.assertIn("국면(+2.0)", plan.pairs[0].reason)
        self.assertIn("국면(+2.0)", text)
        self.assertAlmostEqual(plan.regime_diff_adj, 2.0)

    def test_unknown_sector_blocked_only_when_held_excess(self) -> None:
        excess = sr.HeldRow(
            "E", "과밀", sell_score=40, held_score=40, sector="반도체", sector_excess_pct=3.0, held_bdays=5
        )
        plain = sr.HeldRow("P", "보통", sell_score=TRIGGER + 15, held_score=40, held_bdays=5)
        buy = sr.BuyRow("B", "미확인", buy_score=90, sector="")
        with mock.patch("trading.swap_rebalance._roundtrip_cost_pct", return_value=0.0):
            blocked = sr.propose_rebalance_swaps([excess], [buy], cfg=dict(_CFG))
            allowed = sr.propose_rebalance_swaps([plain], [buy], cfg=dict(_CFG))
        self.assertEqual(blocked.pairs, [])
        self.assertIn("섹터 차단", blocked.skipped)
        self.assertEqual(len(allowed.pairs), 1)

    def test_zero_max_swaps_clamps_to_two(self) -> None:
        holdings = [
            sr.HeldRow(f"H{i}", f"H{i}", sell_score=TRIGGER + 15, held_score=40, held_bdays=5)
            for i in range(4)
        ]
        buys = [sr.BuyRow(f"B{i}", f"B{i}", buy_score=90 - i) for i in range(4)]
        cfg = dict(_CFG)
        cfg["rebalance_max_swaps_per_run"] = 0
        with mock.patch("trading.swap_rebalance._roundtrip_cost_pct", return_value=0.0):
            plan = sr.propose_rebalance_swaps(holdings, buys, cfg=cfg)
        self.assertEqual(plan.max_swaps, 2)
        self.assertEqual(len(plan.pairs), 2)

    def test_empty_plan_keeps_all_skip_reasons(self) -> None:
        protected = sr.HeldRow("Q", "우량", sell_score=TRIGGER, held_score=70, held_bdays=5, sector="반도체")
        excess = sr.HeldRow(
            "E", "과밀", sell_score=40, held_score=40, sector="반도체", sector_excess_pct=3.0, held_bdays=5
        )
        weak = sr.HeldRow("W", "약매도", sell_score=TRIGGER + 15, held_score=40, held_bdays=5, sector="바이오")
        buys = [
            sr.BuyRow("B", "동종", buy_score=90, sector="반도체"),
            sr.BuyRow("C", "저점수", buy_score=55, sector="IT"),
        ]
        cfg = dict(_CFG)
        cfg["rebalance_min_net_gain_pts"] = 80.0
        with mock.patch("trading.swap_rebalance._roundtrip_cost_pct", return_value=0.0):
            plan = sr.propose_rebalance_swaps([protected, excess, weak], buys, cfg=cfg)
        self.assertEqual(plan.pairs, [])
        self.assertIn("보호", plan.skipped)
        self.assertIn("섹터 차단", plan.skipped)
        self.assertIn("순점수차 미달", plan.skipped)


if __name__ == "__main__":
    unittest.main()
