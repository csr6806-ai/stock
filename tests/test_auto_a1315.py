"""auto A13 sector crowd · A14 buy signal TTL · A15 sell pending budget."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from trading.auto_buy import (
    AutoBuyResult,
    BuyCandidate,
    apply_buy_signal_freshness,
    apply_cascade_sector_crowd,
    skip_bucket,
)
from trading.auto_sell import PendingSell, apply_sell_pending_budget


def _cand(code: str, score: int, *, sector: str = "반도체", held: int = 0, skip: str = "") -> BuyCandidate:
    sec = SimpleNamespace(sector=SimpleNamespace(name=sector), budget_ratio=1.0, adjust=0)
    return BuyCandidate(
        rank=1,
        code=code,
        name=code,
        score=score,
        sd_score=score - 5,
        avg_value=100.0,
        stop=9000,
        sector=sec,
        held_qty=held,
        skip=skip,
    )


class TestA13Crowd(unittest.TestCase):
    def test_keeps_top_n_new_only(self) -> None:
        result = AutoBuyResult(1_000_000, "0", 50)
        result.ranked = [
            _cand("A", 80),
            _cand("B", 75),
            _cand("C", 70),
            _cand("D", 90, held=10),  # 추매 — 제외
        ]
        with patch(
            "trading.auto_buy.get_auto_buy_settings",
            return_value={"sector_crowd_gate": True, "crowd_keep_n": 2, "crowd_soften": True},
        ):
            n = apply_cascade_sector_crowd(result)
        self.assertEqual(n, 1)
        self.assertEqual(result.ranked[0].skip, "")
        self.assertEqual(result.ranked[1].skip, "")
        self.assertEqual(result.ranked[2].skip, "")
        self.assertAlmostEqual(result.ranked[2].gemini_scale, 0.5)
        self.assertIn("CROWD", result.ranked[2].note)
        self.assertEqual(result.ranked[3].skip, "")

    def test_hard_skip_when_not_softened(self) -> None:
        result = AutoBuyResult(1_000_000, "0", 50)
        result.ranked = [_cand("A", 80), _cand("B", 75), _cand("C", 70)]
        with patch(
            "trading.auto_buy.get_auto_buy_settings",
            return_value={"sector_crowd_gate": True, "crowd_keep_n": 2, "crowd_soften": False},
        ):
            n = apply_cascade_sector_crowd(result)
        self.assertEqual(n, 1)
        self.assertIn("CROWD", result.ranked[2].skip)
        self.assertEqual(skip_bucket(result.ranked[2].skip), "섹터과밀")


class TestA14Freshness(unittest.TestCase):
    def test_stale_skips_new_scales_held(self) -> None:
        result = AutoBuyResult(1_000_000, "0", 50)
        result.run_at = datetime.now() - timedelta(seconds=1200)
        newbie = _cand("N", 70)
        held = _cand("H", 70, held=5)
        held.gemini_scale = 1.0
        result.ranked = [newbie, held]
        with patch(
            "trading.auto_buy.get_auto_buy_settings",
            return_value={
                "buy_signal_max_age_sec": 900,
                "buy_stale_demote": True,
                "buy_stale_scale": 0.5,
                "buy_stale_soften": True,
            },
        ):
            apply_buy_signal_freshness(result)
        self.assertTrue(result.signal_stale)
        self.assertEqual(newbie.skip, "")
        self.assertAlmostEqual(newbie.gemini_scale, 0.5)
        self.assertIn("STALE", newbie.note)
        self.assertEqual(held.skip, "")
        self.assertAlmostEqual(held.gemini_scale, 0.5)


class TestA15SellBudget(unittest.TestCase):
    def test_defers_mid_over_cap(self) -> None:
        # equity 10_000_000 · cap 40% = 4_000_000
        crit = PendingSell(
            "A", "손절", 100, 10000, 9000, 80, "절대 손절", 3, 100
        )
        crit.urgency_tier = 0
        mid1 = PendingSell("B", "축소1", 100, 10000, 10000, 55, "비중 축소 1/3", 1, 200)
        mid1.urgency_tier = 4  # notional 1_000_000 = 10%
        mid2 = PendingSell("C", "축소2", 400, 10000, 10000, 55, "비중 축소 1/3", 1, 400)
        mid2.urgency_tier = 4  # notional 4_000_000 = 40% → over after mid1
        holdings = [
            SimpleNamespace(code="A", qty=100, price=9000),
            SimpleNamespace(code="B", qty=200, price=10000),
            SimpleNamespace(code="C", qty=400, price=10000),
            SimpleNamespace(code="Z", qty=300, price=10000),
        ]  # equity ≈ 0.9M+2M+4M+3M = 9.9M
        with patch(
            "trading.auto_sell.get_auto_sell_settings",
            return_value={
                "sell_budget_gate": True,
                "sell_budget_pct": 25,
                "sell_budget_exempt_max_tier": 0,
                "sell_budget_partial_slice": False,
                "sell_budget_min_slice_qty": 1,
            },
        ):
            kept, deferred, used, cap = apply_sell_pending_budget(
                [crit, mid1, mid2], holdings
            )
        self.assertEqual(cap, 25)
        codes = [p.code for p in kept]
        self.assertIn("A", codes)
        self.assertIn("B", codes)
        self.assertNotIn("C", codes)
        self.assertEqual([p.code for p in deferred], ["C"])
        self.assertGreater(used, 0)


if __name__ == "__main__":
    unittest.main()
