"""kt00004 과소 예수금 → 비중 한도 붕괴 방지. python -m unittest tests.test_portfolio_deposit_sync"""

from __future__ import annotations

import unittest

from trading.auto_buy import is_max_deposit_mode, max_deposit_first_tranche
from trading.portfolio_manager import (
    MAX_WEIGHT_PCT,
    Portfolio,
    _reconcile_deposit_with_assets,
    sync_portfolio_deposit,
)


class ReconcileDepositTest(unittest.TestCase):
    def test_infers_cash_when_d2_too_small(self) -> None:
        # 추정예탁 95M · 주식 5M → 예수금 90M 이어야 하는데 응답이 1.2만원
        out = _reconcile_deposit_with_assets(
            12_550,
            equity=5_000_000,
            estimated_assets=95_000_000,
        )
        self.assertEqual(out, 90_000_000)

    def test_keeps_small_deposit_when_fully_invested(self) -> None:
        out = _reconcile_deposit_with_assets(
            50_000,
            equity=94_950_000,
            estimated_assets=95_000_000,
        )
        self.assertEqual(out, 50_000)

    def test_no_assets_passthrough(self) -> None:
        self.assertEqual(_reconcile_deposit_with_assets(12_550, equity=0, estimated_assets=0), 12_550)


class SyncPortfolioDepositTest(unittest.TestCase):
    def test_sync_lifts_weight_cap_from_hundreds_of_thousands(self) -> None:
        # 재현: 매입 3M + kt00004 예수금 0 → 종목당 한도 60만원(수십만)
        p = Portfolio(deposit=0, total_purchase=3_000_000, positions={})
        self.assertEqual(p.weight_cap, 600_000)

        budget = 90_000_000
        self.assertTrue(is_max_deposit_mode(budget, budget))
        self.assertTrue(sync_portfolio_deposit(p, budget))
        self.assertEqual(p.deposit, budget)
        # 자산 93M × 20% ≈ 1,860만원 — 더 이상 수십만이 아님
        self.assertEqual(p.weight_cap, (3_000_000 + budget) * MAX_WEIGHT_PCT // 100)
        self.assertGreaterEqual(p.weight_cap, 18_000_000)

        fresh = min(budget, p.room("196170"))
        tranche, _ = max_deposit_first_tranche(fresh, {"max_deposit_first_tranche_ratio": 1.0})
        self.assertEqual(tranche, fresh)
        self.assertGreaterEqual(tranche, 18_000_000)

    def test_sync_noop_when_equal_or_lower(self) -> None:
        p = Portfolio(deposit=90_000_000, total_purchase=1_000_000, positions={})
        self.assertFalse(sync_portfolio_deposit(p, 90_000_000))
        self.assertFalse(sync_portfolio_deposit(p, 50_000_000))  # 하향 안 함
        self.assertEqual(p.deposit, 90_000_000)


if __name__ == "__main__":
    unittest.main()
