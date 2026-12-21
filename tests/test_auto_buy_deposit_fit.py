"""예수금 < 요청 예산일 때 하향 조정.  python -m unittest tests.test_auto_buy_deposit_fit -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class FitBudgetToDepositTest(unittest.TestCase):
    def test_clamps_when_deposit_below_budget(self) -> None:
        from trading.auto_buy import fit_budget_to_deposit

        with mock.patch("trading.auto_buy.available_deposit", return_value=91_172_540):
            fitted, deposit = fit_budget_to_deposit("http://x", 91_297_060)
        self.assertEqual(fitted, 91_172_540)
        self.assertEqual(deposit, 91_172_540)

    def test_keeps_budget_when_deposit_covers(self) -> None:
        from trading.auto_buy import fit_budget_to_deposit

        with mock.patch("trading.auto_buy.available_deposit", return_value=100_000_000):
            fitted, deposit = fit_budget_to_deposit("http://x", 50_000_000)
        self.assertEqual(fitted, 50_000_000)
        self.assertEqual(deposit, 100_000_000)

    def test_raises_when_deposit_below_min(self) -> None:
        from trading.auto_buy import AutoBuyError, fit_budget_to_deposit

        with mock.patch("trading.auto_buy.available_deposit", return_value=5_000):
            with self.assertRaises(AutoBuyError) as ctx:
                fit_budget_to_deposit("http://x", 1_000_000, min_budget=10_000)
        self.assertIn("최소 투자금액", str(ctx.exception))

    def test_check_deposit_no_longer_cancels_on_shortfall(self) -> None:
        from trading.auto_buy import check_deposit

        with mock.patch("trading.auto_buy.available_deposit", return_value=91_172_540):
            dep = check_deposit("http://x", 91_297_060)
        self.assertEqual(dep, 91_172_540)

    def test_buy_from_total_fits_budget(self) -> None:
        from trading import auto_buy as ab

        from trading.portfolio_manager import Portfolio

        result = ab.AutoBuyResult(91_297_060, "0", 60)
        portfolio = Portfolio(deposit=80_000_000, total_purchase=0)
        # all skip → early return before deposit; force path through fit by one non-skip cand
        cand = mock.Mock(spec=ab.BuyCandidate)
        cand.skip = ""
        with mock.patch.object(ab, "passes_min_score", return_value=True), mock.patch.object(
            ab, "rank_candidates", return_value=[cand]
        ), mock.patch.object(ab, "apply_filters"), mock.patch.object(
            ab, "market_closed_reason", return_value=None
        ), mock.patch.object(ab, "apply_buy_gemini_gate"), mock.patch(
            "trading.auto_gemini.enrich_auto_buy_gemini"
        ), mock.patch.object(ab, "apply_cascade_sector_crowd"), mock.patch.object(
            ab, "apply_buy_signal_freshness"
        ), mock.patch.object(
            ab, "fit_budget_to_deposit", return_value=(91_172_540, 91_172_540)
        ) as fit, mock.patch.object(
            ab, "is_max_deposit_mode", return_value=True
        ), mock.patch("asyncio.run") as run, mock.patch.object(
            ab, "format_risk_sizing_report", return_value=""
        ), mock.patch.object(ab, "format_vi_guard_report", return_value=""), mock.patch.object(
            ab, "format_compound_soften_summary", return_value=""
        ), mock.patch.object(
            ab, "format_sizing_cap_summary", return_value=""
        ), mock.patch.object(
            ab, "format_condition_amount_cap_report", return_value=""
        ), mock.patch.object(ab, "prepare_panic_pending"):
            ab._buy_from_total(
                "http://x",
                91_297_060,
                {"limit_ticks": 0},
                result,
                [mock.Mock()],
                [],
                portfolio,
                "auto_buy",
            )
        fit.assert_called_once_with("http://x", 91_297_060)
        self.assertEqual(result.budget, 91_172_540)
        self.assertEqual(result.deposit, 91_172_540)
        self.assertIn("하향", result.budget_fit_note)
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
