"""auto A4 urgency sort · A5 rebalance protect · A6 buy followup.  python -m unittest tests.test_auto_a456"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.auto_sell import PendingSell, sort_pending_urgency, urgency_tier


def _p(code: str, sell_type: str, *, qty=10, price=9000, avg=10000, thirds=2, kind="", score=50) -> PendingSell:
    return PendingSell(
        code, code, qty, avg, price, score, sell_type, thirds, qty, 0, 3 if thirds >= 3 else 2, qty, kind=kind
    )


class UrgencySortTest(unittest.TestCase):
    def test_tiers_and_order(self) -> None:
        hard = _p("A", "절대 손절")
        take = _p("B", "최종 익절 +20%")
        reduce = PendingSell(
            "C", "C", 3, 10000, 9000, 50, "비중 축소 1/3", 1, 10, 0, 1, 10
        )
        rebal = _p("D", "현금 비중 리밸런싱", kind="rebalance")
        self.assertEqual(urgency_tier(hard), 0)
        self.assertEqual(urgency_tier(take), 1)
        self.assertEqual(urgency_tier(rebal), 3)
        self.assertEqual(urgency_tier(reduce), 4)
        out = sort_pending_urgency([reduce, rebal, take, hard])
        self.assertEqual([p.code for p in out], ["A", "B", "D", "C"])


class RebalanceProtectTest(unittest.TestCase):
    def test_skips_high_score_ok_return(self) -> None:
        from trading.portfolio_risk import PortfolioRiskManager

        weak = SimpleNamespace(
            code="W", name="약체", qty=10, price=10000, evaluation=100_000, return_bp=-800
        )
        strong = SimpleNamespace(
            code="S", name="우량", qty=10, price=10000, evaluation=100_000, return_bp=500
        )
        portfolio = SimpleNamespace(
            market_assets=1_000_000,
            equity_value=800_000,
            positions={"W": weak, "S": strong},
        )
        mgr = PortfolioRiskManager(
            {
                "enabled": True,
                "rebalance_enabled": True,
                "rebalance_min_excess_pct": 0.1,
                "rebalance_protect_score": 60,
                "rebalance_protect_return_pct": -3.0,
                "bull_min_score": 20,
                "bear_max_score": -15,
                "equity_bull_pct": 100,
                "equity_neutral_pct": 50,
                "equity_bear_pct": 30,
                "include_external_accounts": False,
            }
        )
        # Force excess: mock exposure_limit to 50%
        limit = SimpleNamespace(limit_pct=50.0, score=0, label="Neutral 50%", panic=False)
        with mock.patch.object(mgr, "exposure_limit", return_value=limit):
            plan = mgr.plan_rebalance(
                portfolio, {}, score_by_code={"W": 40, "S": 75}
            )
        codes = [s.code for s in plan.sells]
        self.assertIn("W", codes)
        self.assertNotIn("S", codes)


class LimitFollowupTest(unittest.TestCase):
    def test_schedules_on_limit_buy(self) -> None:
        from trading.auto_buy import BuyCandidate, _send_buy

        c = BuyCandidate(1, "005930", "삼성", 70, 60, 1000, 70000)
        c.qty = 1
        c.price = 70000
        c.order_price = 70100
        with (
            mock.patch(
                "utils.settings.get_auto_buy_settings",
                return_value={"limit_followup": True},
            ),
            mock.patch("utils.settings.get_buy_time_settings", return_value=(30, "cancel")),
            mock.patch("trading.buy_followup.snapshot_before_buy", return_value=(0, frozenset())),
            mock.patch(
                "trading.auto_buy.guarded_buy",
                return_value={"return_code": 0, "ord_no": "123"},
            ),
            mock.patch("trading.trade_log.register_order"),
            mock.patch("trading.auto_buy.record_entry"),
            mock.patch("trading.auto_buy.fractional") as frac,
            mock.patch("trading.auto_buy.auto_stop") as stop,
            mock.patch("trading.buy_followup.schedule_buy_followup") as sched,
            mock.patch("utils.trade_strategy.strategy_scope"),
        ):
            frac.register_buy = mock.Mock()
            stop.register_stop = mock.Mock(
                return_value=SimpleNamespace(stop_price=65000, tp1=0, tp2=0)
            )
            stop.registered_codes = mock.Mock(return_value=set())
            _send_buy("http://x", c)
        self.assertTrue(sched.called)
        job = sched.call_args[0][0]
        self.assertEqual(job.ord_no, "123")
        self.assertEqual(job.ord_uv, 70100)


class SettingsA456Test(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_auto_buy_settings, get_auto_sell_settings, get_portfolio_risk

        self.assertTrue(get_auto_sell_settings()["urgency_sort"])
        self.assertTrue(get_auto_buy_settings()["limit_followup"])
        risk = get_portfolio_risk()
        self.assertEqual(int(risk.get("rebalance_protect_score", 60)), 60)


if __name__ == "__main__":
    unittest.main()
