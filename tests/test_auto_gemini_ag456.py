"""auto Gemini AG4 timing · AG5 scale-in · AG6 sell rank.  python -m unittest tests.test_auto_gemini_ag456"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.auto_gemini import apply_buy_timing_gate, apply_scale_in_gate, rank_sell_pending
from trading.auto_sell import PendingSell


def _pending(code: str, qty: int = 10, score: int = 70) -> PendingSell:
    return PendingSell(code, code, qty, 10000, 9000, score, "비중 축소", 2, qty, 0, 2, qty)


class BuyTimingGateTest(unittest.TestCase):
    def test_wait_and_scale(self) -> None:
        from trading.auto_buy import AutoBuyResult, BuyCandidate

        result = AutoBuyResult(1_000_000, "0", 50)
        a = BuyCandidate(1, "A", "가", 70, 60, 1000, 10000, plan={"rr": 0.8, "low_reward": True})
        b = BuyCandidate(2, "B", "나", 68, 60, 1000, 10000, plan={"rr": 2.5})
        c = BuyCandidate(3, "C", "다", 55, 40, 1000, 10000)  # below place_above — not gated
        result.ranked = [a, b, c]
        rows = [
            {"code": "A", "action": "WAIT", "rationale": "추격"},
            {"code": "B", "action": "SCALE", "rationale": "축소"},
        ]
        cfg = {"buy_timing": "confirm", "auto_place_above": 65, "timing_wait_soften": False}
        with (
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.auto_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            apply_buy_timing_gate(result, cfg)
        self.assertTrue(a.skip.startswith("AI 타이밍 WAIT"))
        self.assertEqual(b.gemini_scale, 0.5)
        self.assertFalse(c.skip)
        self.assertIn("WAIT", result.timing_gate_summary)


class ScaleInGateTest(unittest.TestCase):
    def test_halt_half(self) -> None:
        from trading.auto_buy import AutoBuyResult, BuyCandidate

        result = AutoBuyResult(1_000_000, "0", 50)
        scale = SimpleNamespace(label="추매가능", reason="ok", return_bp=-200, held=True)
        a = BuyCandidate(1, "A", "가", 62, 50, 1000, 10000, scale_in=scale, held_qty=10, held_avg=12000)
        b = BuyCandidate(2, "B", "나", 61, 50, 1000, 10000, scale_in=scale, held_qty=5, held_avg=10000)
        result.ranked = [a, b]
        rows = [
            {"code": "A", "action": "HALT", "rationale": "물타기"},
            {"code": "B", "action": "HALF", "rationale": "축소"},
        ]
        with (
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.auto_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            apply_scale_in_gate(result, {"scale_in_gemini": "confirm"})
        self.assertTrue(a.skip.startswith("AI 추매 HALT"))
        self.assertEqual(b.gemini_scale, 0.5)


class SellRankTest(unittest.TestCase):
    def test_reorders(self) -> None:
        a, b = _pending("A", score=60), _pending("B", score=80)
        rows = [
            {"code": "B", "priority": 1, "rationale": "손실 큼"},
            {"code": "A", "priority": 2, "rationale": "다음"},
        ]
        with (
            mock.patch(
                "utils.settings.get_auto_sell_settings",
                return_value={"sell_rank": "advisory"},
            ),
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.auto_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            out = rank_sell_pending([a, b])
        self.assertEqual([p.code for p in out], ["B", "A"])
        self.assertIn("손실", out[0].rank_note)


class SettingsAg456Test(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_auto_buy_settings, get_auto_sell_settings

        buy = get_auto_buy_settings()
        sell = get_auto_sell_settings()
        self.assertEqual(buy["buy_timing"], "confirm")
        self.assertEqual(buy["scale_in_gemini"], "confirm")
        self.assertEqual(sell["sell_rank"], "advisory")


if __name__ == "__main__":
    unittest.main()
