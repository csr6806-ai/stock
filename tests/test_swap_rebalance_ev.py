"""교체 매매 국면 허들 · 순 점수차 · 신규 보유 유예.
python -m unittest tests.test_swap_rebalance_ev
"""

from __future__ import annotations

import re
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
    "rebalance_min_hold_bdays_by_strategy": {"단타": 0, "역매공파": 1, "스윙": 2, "default": 1},
    "rebalance_regime_diff_adj": {"bull": -2.0, "sideways": 0.0, "bear": 4.0, "panic": 999.0},
    "rebalance_pause_in_panic": True,
    "rebalance_optimize_net_gain": True,
    "rebalance_min_net_gain_pts": 0.0,
}


def _patch_cost(cost=0.33):
    return mock.patch("trading.swap_rebalance._roundtrip_cost_pct", return_value=cost)


class RegimeHurdleTest(unittest.TestCase):
    def test_regime_min_diff_and_cost_floor(self) -> None:
        with _patch_cost(0.33):
            _b, cost, bull = sr.cost_adjusted_min_diff(_CFG, regime_label="BULL")
            _b, _c, side = sr.cost_adjusted_min_diff(_CFG, regime_label="")
            _b, _c, bear = sr.cost_adjusted_min_diff(_CFG, regime_label="BEAR")
            wild = dict(_CFG)
            wild["rebalance_regime_diff_adj"] = {"bull": -100.0}
            _b, cost2, floored = sr.cost_adjusted_min_diff(wild, regime_label="강세 BULL")
        self.assertEqual(cost, 3.3)
        self.assertEqual(bull, 11.3)
        self.assertEqual(side, 13.3)
        self.assertEqual(bear, 17.3)
        self.assertGreaterEqual(floored, cost2)

    def test_panic_pause_toggle(self) -> None:
        holdings = [sr.HeldRow("H1", "보유", sell_score=TRIGGER, held_score=50)]
        buys = [sr.BuyRow("B1", "신규", buy_score=80)]
        with _patch_cost(0.0):
            paused = sr.propose_rebalance_swaps(holdings, buys, cfg=dict(_CFG), regime_label="PANIC")
            cfg = dict(_CFG)
            cfg["rebalance_pause_in_panic"] = False
            cfg["rebalance_regime_diff_adj"] = {
                "bull": -2.0,
                "sideways": 0.0,
                "bear": 4.0,
                "panic": 0.0,
            }
            opened = sr.propose_rebalance_swaps(holdings, buys, cfg=cfg, regime_label="PANIC")
            still_high = sr.propose_rebalance_swaps(
                holdings, buys, cfg={**_CFG, "rebalance_pause_in_panic": False}, regime_label="PANIC"
            )
        self.assertEqual(paused.pairs, [])
        self.assertIn("PANIC", paused.skipped)
        self.assertEqual(len(opened.pairs), 1)
        self.assertEqual(still_high.pairs, [])


class NetGainAndGuardTest(unittest.TestCase):
    def test_optimize_picks_higher_total_net_gain(self) -> None:
        holdings = [
            sr.HeldRow("A", "A", sell_score=90, held_score=50),
            sr.HeldRow("B", "B", sell_score=86, held_score=40),
        ]
        # 그리디는 매도점수 높은 A가 X를 가져 순점수차 12만 남긴다.
        # 순점수차 최적화는 B-X(18)를 먼저 고른다. Y는 양쪽 모두 허들 미달.
        buys = [sr.BuyRow("X", "X", buy_score=90), sr.BuyRow("Y", "Y", buy_score=80)]
        cfg = dict(_CFG)
        cfg["rebalance_max_swaps_per_run"] = 1
        with _patch_cost(0.0):
            plan = sr.propose_rebalance_swaps(holdings, buys, cfg=cfg)
            greedy_cfg = dict(cfg)
            greedy_cfg["rebalance_optimize_net_gain"] = False
            greedy = sr.propose_rebalance_swaps(holdings, buys, cfg=greedy_cfg)
        opt = sum(p.net_score_gain for p in plan.pairs)
        base = sum(p.net_score_gain for p in greedy.pairs)
        self.assertGreater(opt, base)
        self.assertEqual({p.sell_code: p.buy_code for p in plan.pairs}, {"B": "X"})
        self.assertEqual({p.sell_code: p.buy_code for p in greedy.pairs}, {"A": "X"})

    def test_new_swing_hold_grace_and_exceptions(self) -> None:
        held = sr.HeldRow(
            "H1", "스윙주", sell_score=40, held_score=55, held_bdays=1, strategy_key="스윙"
        )
        protected, reason = sr._protect_reason(
            held, thr=TRIGGER, min_excess=2.0, protect_score=60, cfg=dict(_CFG)
        )
        self.assertTrue(protected)
        self.assertIn("신규 보유 유예", reason)
        buys = [sr.BuyRow("B1", "신규", buy_score=80)]
        with _patch_cost(0.0):
            plan = sr.propose_rebalance_swaps([held], buys, cfg=dict(_CFG))
        self.assertEqual(plan.pairs, [])

        triggered = sr.HeldRow(
            "H1", "스윙주", sell_score=TRIGGER + 15, held_score=55, held_bdays=1, strategy_key="스윙"
        )
        allowed, _ = sr._protect_reason(
            triggered, thr=TRIGGER, min_excess=2.0, protect_score=60, cfg=dict(_CFG)
        )
        self.assertFalse(allowed)
        with _patch_cost(0.0):
            plan = sr.propose_rebalance_swaps([triggered], buys, cfg=dict(_CFG))
        self.assertEqual(len(plan.pairs), 1)

        excess = sr.HeldRow(
            "H1",
            "스윙주",
            sell_score=40,
            held_score=55,
            sector_excess_pct=5.0,
            sector="반도체",
            held_bdays=1,
            strategy_key="스윙",
        )
        allowed, _ = sr._protect_reason(
            excess, thr=TRIGGER, min_excess=2.0, protect_score=60, cfg=dict(_CFG)
        )
        self.assertFalse(allowed)
        with _patch_cost(0.0):
            plan = sr.propose_rebalance_swaps(
                [excess], [sr.BuyRow("B1", "신규", buy_score=80, sector="바이오")], cfg=dict(_CFG)
            )
        self.assertEqual(len(plan.pairs), 1)

    def test_max_swaps_caps_extra_pairs(self) -> None:
        holdings = [
            sr.HeldRow(f"H{i}", f"H{i}", sell_score=TRIGGER, held_score=40) for i in range(4)
        ]
        buys = [sr.BuyRow(f"B{i}", f"B{i}", buy_score=80 - i) for i in range(4)]
        with _patch_cost(0.0):
            plan = sr.propose_rebalance_swaps(holdings, buys, cfg=dict(_CFG))
        self.assertEqual(len(plan.pairs), 2)
        self.assertEqual(plan.capped_count, 2)

    def test_legacy_none_bdays_and_bad_cfg_fail_open(self) -> None:
        held = sr.HeldRow("H1", "레거시", sell_score=TRIGGER, held_score=50, held_bdays=None)
        buys = [sr.BuyRow("B1", "신규", buy_score=70, sector="")]
        cfg = dict(_CFG)
        cfg["rebalance_max_swaps_per_run"] = "bad"
        cfg["rebalance_min_net_gain_pts"] = float("nan")
        cfg["rebalance_regime_diff_adj"] = {"sideways": "nope"}
        with _patch_cost(0.0):
            plan = sr.propose_rebalance_swaps([held], buys, cfg=cfg)
        self.assertEqual(len(plan.pairs), 1)

    def test_report_emoji_free(self) -> None:
        plan = sr.SwapPlan(
            pairs=[sr.SwapPair("H1", "매도주", 80, "B1", "매수주", 90, reason="순 점수차 +12.0pt")],
            cost_hurdle_pts=3.3,
            effective_min_diff=13.3,
            regime_key="sideways",
            max_swaps=2,
        )
        with mock.patch("trading.swap_rebalance.get_portfolio_risk", return_value=dict(_CFG)):
            text = sr.format_swap_plan_report(plan)
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("*", text)
        self.assertIn("-", text)
        self.assertIn(">", text)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF]", text))


if __name__ == "__main__":
    unittest.main()
