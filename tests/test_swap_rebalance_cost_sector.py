"""교체 매매 왕복비용 허들 · 동일/초과 섹터 차단 · 섹터 hard 리밸런싱."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading import swap_rebalance as sr
from trading.portfolio_risk import PortfolioRiskManager, RebalancePlan
from trading.recm_sell_scoring import TRIGGER


_RISK = {
    "rebalance_enabled": True,
    "rebalance_min_excess_pct": 2.0,
    "rebalance_min_score_diff": 10,
    "rebalance_protect_score": 60,
    "rebalance_protect_return_pct": -3.0,
    "rebalance_cost_score_mult": 10.0,
    "rebalance_block_same_sector_swap": True,
    "rebalance_sector_excess_enabled": True,
    "sector_hard_pct": 30.0,
    "include_external_accounts": False,
}


class CostHurdleTest(unittest.TestCase):
    def test_effective_min_diff_includes_cost(self) -> None:
        with mock.patch(
            "trading.swap_rebalance._roundtrip_cost_pct", return_value=0.33
        ), mock.patch(
            "trading.swap_rebalance.get_portfolio_risk", return_value=dict(_RISK)
        ):
            base, cost, eff = sr.cost_adjusted_min_diff()
        self.assertEqual(base, 10.0)
        self.assertEqual(cost, 3.3)
        self.assertEqual(eff, 13.3)

    def test_marginal_score_blocked_by_cost(self) -> None:
        # +12 ≥ 기본 10 이지만 비용보정 후 13.3 미달
        holdings = [
            sr.HeldRow("H1", "보유", sell_score=TRIGGER + 15, held_score=50, sector_excess_pct=0),
        ]
        buys = [sr.BuyRow("B1", "신규", buy_score=62)]
        with mock.patch(
            "trading.swap_rebalance._roundtrip_cost_pct", return_value=0.33
        ), mock.patch(
            "trading.swap_rebalance.get_portfolio_risk", return_value=dict(_RISK)
        ):
            plan = sr.propose_rebalance_swaps(holdings, buys)
        self.assertEqual(plan.pairs, [])
        self.assertAlmostEqual(plan.effective_min_diff, 13.3)
        self.assertIn("점수차", plan.skipped)

    def test_cost_fallback_on_error(self) -> None:
        with mock.patch(
            "utils.trade_costs.roundtrip_cost_pct", side_effect=RuntimeError("x")
        ):
            self.assertEqual(sr._roundtrip_cost_pct(), 0.25)


class SameSectorBlockTest(unittest.TestCase):
    def test_blocks_same_overweight_sector(self) -> None:
        holdings = [
            sr.HeldRow(
                "H1",
                "반도체약",
                sell_score=40,
                held_score=55,
                sector_excess_pct=5.0,
                sector="반도체",
            ),
        ]
        buys = [
            sr.BuyRow("B1", "반도체강", buy_score=80, sector="반도체"),
            sr.BuyRow("B2", "바이오강", buy_score=75, sector="바이오"),
        ]
        with mock.patch(
            "trading.swap_rebalance._roundtrip_cost_pct", return_value=0.0
        ), mock.patch(
            "trading.swap_rebalance.get_portfolio_risk", return_value=dict(_RISK)
        ):
            plan = sr.propose_rebalance_swaps(holdings, buys)
        self.assertEqual(len(plan.pairs), 1)
        self.assertEqual(plan.pairs[0].buy_code, "B2")

    def test_fail_open_when_sector_missing(self) -> None:
        holdings = [
            sr.HeldRow(
                "H1",
                "미확인",
                sell_score=TRIGGER,
                held_score=50,
                sector_excess_pct=0,
                sector="",
            ),
        ]
        buys = [sr.BuyRow("B1", "신규", buy_score=70, sector="")]
        with mock.patch(
            "trading.swap_rebalance._roundtrip_cost_pct", return_value=0.0
        ), mock.patch(
            "trading.swap_rebalance.get_portfolio_risk", return_value=dict(_RISK)
        ):
            plan = sr.propose_rebalance_swaps(holdings, buys)
        self.assertEqual(len(plan.pairs), 1)
        self.assertEqual(plan.pairs[0].buy_code, "B1")

    def test_protect_high_score_without_trigger(self) -> None:
        holdings = [
            sr.HeldRow(
                "H1",
                "우량",
                sell_score=40,
                held_score=70,
                sector_excess_pct=0,
                sector="바이오",
            ),
        ]
        buys = [sr.BuyRow("B1", "신규", buy_score=90, sector="IT")]
        with mock.patch(
            "trading.swap_rebalance._roundtrip_cost_pct", return_value=0.0
        ), mock.patch(
            "trading.swap_rebalance.get_portfolio_risk", return_value=dict(_RISK)
        ):
            plan = sr.propose_rebalance_swaps(holdings, buys)
        self.assertEqual(plan.pairs, [])
        self.assertIn("후보 없음", plan.skipped)


class SectorHardRebalanceTest(unittest.TestCase):
    def _pos(self, code, name, *, qty, price, purchase=None, return_bp=-500):
        purchase = purchase if purchase is not None else qty * price
        return SimpleNamespace(
            code=code,
            name=name,
            qty=qty,
            price=price,
            evaluation=qty * price,
            purchase=purchase,
            return_bp=return_bp,
        )

    def test_sector_trim_when_equity_ok(self) -> None:
        # assets=10_000_000, equity at neutral 70% target → excess small
        # sector 반도체 40% > 30%+2%
        positions = {
            "A": self._pos("A", "반도A", qty=100, price=30000, return_bp=-800),  # 3M
            "B": self._pos("B", "반도B", qty=50, price=20000, return_bp=-1000),  # 1M
            "C": self._pos("C", "바이오", qty=100, price=20000, return_bp=200),  # 2M
        }
        # equity=6M, deposit so assets large → equity under limit
        portfolio = SimpleNamespace(
            positions=positions,
            market_assets=10_000_000,
            equity_value=6_000_000,
            deposit=4_000_000,
        )
        cfg = {
            **_RISK,
            "enabled": True,
            "equity_bull_pct": 100.0,
            "equity_neutral_pct": 70.0,
            "equity_bear_pct": 30.0,
            "bull_min_score": 20,
            "bear_max_score": -15,
        }
        mgr = PortfolioRiskManager(
            cfg,
            sector_of=lambda c: "반도체" if c in ("A", "B") else "바이오",
            market_of=lambda c: "0",
        )
        markets = {"0": SimpleNamespace(score=0, panic=False)}
        with mock.patch.object(
            mgr, "exposure_limit", return_value=SimpleNamespace(
                score=0, regime="Neutral", limit_pct=70.0, panic=False, label="Neutral → 70%"
            )
        ):
            # equity 6M, target 7M → excess negative → sector path
            plan = mgr.plan_rebalance(portfolio, markets, score_by_code={"A": 30, "B": 20, "C": 50})
        self.assertTrue(plan.sells)
        self.assertTrue(all("섹터 비중 초과" in s.reason for s in plan.sells))
        self.assertTrue(any(s.code in ("A", "B") for s in plan.sells))
        self.assertFalse(any(s.code == "C" for s in plan.sells))

    def test_sector_disabled(self) -> None:
        cfg = {**_RISK, "enabled": True, "rebalance_sector_excess_enabled": False}
        mgr = PortfolioRiskManager(cfg, sector_of=lambda c: "반도체", market_of=lambda c: "0")
        portfolio = SimpleNamespace(
            positions={"A": self._pos("A", "A", qty=100, price=40000)},
            market_assets=10_000_000,
            equity_value=4_000_000,
            deposit=6_000_000,
        )
        with mock.patch.object(
            mgr,
            "exposure_limit",
            return_value=SimpleNamespace(
                score=0, regime="Neutral", limit_pct=70.0, panic=False, label="x"
            ),
        ):
            plan = mgr.plan_rebalance(portfolio, {})
        self.assertEqual(plan.sells, [])


class SettingsAndReportTest(unittest.TestCase):
    def test_settings_defaults(self) -> None:
        from utils.settings import get_portfolio_risk

        with mock.patch(
            "utils.settings.load_settings",
            return_value={"portfolio_risk": {"enabled": True}},
        ):
            cfg = get_portfolio_risk()
        self.assertEqual(cfg["rebalance_cost_score_mult"], 10.0)
        self.assertTrue(cfg["rebalance_block_same_sector_swap"])
        self.assertTrue(cfg["rebalance_sector_excess_enabled"])

    def test_report_format(self) -> None:
        plan = sr.SwapPlan(
            pairs=[
                sr.SwapPair("H1", "매도주", 80, "B1", "매수주", 90, reason="테스트"),
            ],
            cost_hurdle_pts=3.3,
            effective_min_diff=13.3,
        )
        with mock.patch(
            "trading.swap_rebalance.get_portfolio_risk",
            return_value={"rebalance_min_score_diff": 10},
        ):
            text = sr.format_swap_plan_report(plan)
        self.assertIn("[1] 포트폴리오 리밸런싱 점검", text)
        self.assertIn("최소 점수차 13.3점", text)
        self.assertIn("매도주(H1) -> 매수 후보: 매수주(B1)", text)
        self.assertIn("====================", text)


class AdvisorSectorPassTest(unittest.TestCase):
    def test_propose_swap_passes_sector(self) -> None:
        from trading.portfolio_advisor import propose_swap_candidates

        held = [
            sr.HeldRow(
                "H1",
                "보유",
                sell_score=TRIGGER,
                held_score=50,
                sector_excess_pct=5.0,
                sector="반도체",
            )
        ]
        buys = [
            {"code": "B1", "name": "동섹터", "buy_score": 80, "sector": "반도체"},
            {"code": "B2", "name": "이섹터", "buy_score": 78, "sector": "바이오"},
        ]
        with mock.patch(
            "trading.swap_rebalance._roundtrip_cost_pct", return_value=0.0
        ), mock.patch(
            "trading.swap_rebalance.get_portfolio_risk", return_value=dict(_RISK)
        ):
            plan = propose_swap_candidates(held, buys)
        self.assertEqual(len(plan.pairs), 1)
        self.assertEqual(plan.pairs[0].buy_code, "B2")


if __name__ == "__main__":
    unittest.main()
