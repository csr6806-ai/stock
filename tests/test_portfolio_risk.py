"""포트폴리오 리스크 — 섹터 Hard/Soft · 시황 연동 주식 비중 · 리밸런싱 순차 매도 검증.
python -m unittest tests.test_portfolio_risk"""

import unittest
from types import SimpleNamespace

from trading.portfolio_manager import Portfolio, Position
from trading.portfolio_risk import ACTION_ALLOW, ACTION_REJECT, ACTION_SCALE, PortfolioRiskManager

CFG = {
    "enabled": True,
    "sector_max_count": 3,
    "sector_count_enforce_above_pct": 0.0,
    "sector_hard_pct": 30.0,
    "sector_soft_pct": 20.0,
    "sector_soft2_pct": 25.0,
    "bull_min_score": 20,
    "bear_max_score": -15,
    "equity_bull_pct": 100.0,
    "equity_neutral_pct": 70.0,
    "equity_bear_pct": 85.0,
    "equity_panic_pct": 50.0,
    "rebalance_enabled": True,
    "rebalance_min_excess_pct": 2.0,
    "include_external_accounts": False,
}
SECTOR = {"A1": "반도체", "A2": "반도체", "A3": "반도체", "A4": "반도체", "B1": "2차전지", "B2": "2차전지", "C1": "은행"}
MARKET = {"A1": "0", "A2": "0", "A3": "10", "A4": "0", "B1": "10", "B2": "10", "C1": "0"}


def _mk(score: int, panic: bool = False, name: str = "코스피") -> SimpleNamespace:
    return SimpleNamespace(score=score, panic=panic, kr_name=name)


def _markets(kospi: int, kosdaq: int, *, panic: bool = False) -> dict:
    return {"0": _mk(kospi, name="코스피"), "10": _mk(kosdaq, panic, "코스닥")}


def _pos(code: str, value: int, *, price: int = 10_000, ret_pct: float = 0.0) -> Position:
    qty = value // price
    avg = int(price / (1 + ret_pct / 100))
    return Position(code, f"종목{code}", qty, avg, price, avg * qty, price * qty)


def _portfolio(deposit: int, *positions: Position) -> Portfolio:
    return Portfolio(deposit, sum(p.purchase for p in positions), {p.code: p for p in positions})


def _manager(**over) -> PortfolioRiskManager:
    return PortfolioRiskManager({**CFG, **over}, sector_of=SECTOR.get, market_of=MARKET.get)


BULL = _markets(25, 25)


class ExposureLimitTest(unittest.TestCase):
    def test_regimes(self) -> None:
        pf = _portfolio(5_000_000, _pos("A1", 5_000_000))
        m = _manager()
        self.assertEqual(m.exposure_limit(pf, BULL).limit_pct, 100)
        self.assertEqual(m.exposure_limit(pf, _markets(0, 0)).limit_pct, 70)
        self.assertEqual(m.exposure_limit(pf, _markets(-15, 25)).limit_pct, 85)  # 보유는 코스피뿐 → 코스피 점수
        self.assertEqual(m.exposure_limit(pf, _markets(25, 25, panic=True)).limit_pct, 100)  # 코스닥 보유 없음

    def test_weighted_by_holdings_market(self) -> None:
        # 코스피 750만(+25) · 코스닥 250만(-20) → 가중 +13.75 → Neutral
        pf = _portfolio(0, _pos("A1", 7_500_000), _pos("B1", 2_500_000))
        lim = _manager().exposure_limit(pf, _markets(25, -20))
        self.assertAlmostEqual(lim.score, 13.75)
        self.assertEqual((lim.regime, lim.limit_pct), ("Neutral", 70))

    def test_panic_market_in_weights_forces_bear(self) -> None:
        pf = _portfolio(0, _pos("A1", 9_000_000), _pos("B1", 1_000_000))
        self.assertEqual(_manager().exposure_limit(pf, _markets(25, -5, panic=True)).limit_pct, 50)

    def test_no_holdings_uses_average(self) -> None:
        lim = _manager().exposure_limit(_portfolio(10_000_000), _markets(30, 0))
        self.assertAlmostEqual(lim.score, 15.0)


class SectorLimitTest(unittest.TestCase):
    def test_hard_reject_by_count(self) -> None:
        pf = _portfolio(70_000_000, _pos("A1", 1_000_000), _pos("A2", 1_000_000), _pos("A3", 1_000_000))
        d = _manager().evaluate_buy(pf, "A4", 1_000_000, markets=BULL)
        self.assertEqual(d.action, ACTION_REJECT)
        self.assertIn("반도체 섹터 과노출", d.message)

    def test_existing_holding_add_does_not_add_count(self) -> None:
        pf = _portfolio(70_000_000, _pos("A1", 1_000_000), _pos("A2", 1_000_000), _pos("A3", 1_000_000))
        d = _manager().evaluate_buy(pf, "A1", 1_000_000, markets=BULL)
        self.assertNotEqual(d.action, ACTION_REJECT)

    def test_hard_reject_by_weight(self) -> None:
        pf = _portfolio(7_200_000, _pos("A1", 2_800_000))  # 28% + 5% = 33%
        d = _manager().evaluate_buy(pf, "A2", 500_000, markets=BULL)
        self.assertEqual(d.action, ACTION_REJECT)

    def test_soft_half(self) -> None:
        pf = _portfolio(8_000_000, _pos("A1", 2_000_000))  # 20% + 2% = 22% → 1/2
        d = _manager().evaluate_buy(pf, "A2", 200_000, markets=BULL)
        self.assertEqual((d.action, d.allowed), (ACTION_SCALE, 100_000))
        self.assertIn("scale=0.50", d.message)

    def test_soft_third(self) -> None:
        pf = _portfolio(7_400_000, _pos("A1", 2_600_000))  # 26% → 1/3
        d = _manager().evaluate_buy(pf, "A2", 300_000, markets=BULL)
        self.assertEqual(d.allowed, 100_000)

    def test_third_stock_count_warning(self) -> None:
        pf = _portfolio(98_000_000, _pos("A1", 1_000_000), _pos("A2", 1_000_000))
        d = _manager(sector_soft_count=2, sector_soft_scale=0.6).evaluate_buy(
            pf, "A3", 1_000_000, markets=BULL
        )
        self.assertEqual(d.allowed, 600_000)
        self.assertIn("SECTOR_SOFT_COUNT", d.message)

    def test_soft_disabled_for_final_gate(self) -> None:
        pf = _portfolio(8_000_000, _pos("A1", 2_000_000))
        d = _manager().evaluate_buy(pf, "A2", 200_000, markets=BULL, soft=False)
        self.assertEqual((d.action, d.allowed), (ACTION_ALLOW, 200_000))

    def test_in_run_pending_counts(self) -> None:
        pf = _portfolio(97_000_000, _pos("A1", 1_000_000), _pos("A2", 1_000_000))
        d = _manager().evaluate_buy(pf, "A4", 1_000_000, markets=BULL, pending=[("A3", 1_000_000)])
        self.assertEqual(d.action, ACTION_REJECT)  # 같은 실행에서 A3 를 이미 접수 → 4번째 종목


class EquityExposureTest(unittest.TestCase):
    def test_scale_to_room(self) -> None:
        pf = _portfolio(3_500_000, _pos("C1", 6_500_000))  # Neutral 70% · 주식 65% → 여력 50만
        d = _manager().evaluate_buy(pf, "B1", 1_000_000, markets=_markets(0, 0))
        self.assertEqual((d.action, d.allowed), (ACTION_SCALE, 500_000))
        self.assertIn("[Market]", d.message)

    def test_reject_at_cap(self) -> None:
        pf = _portfolio(1_000_000, _pos("C1", 9_000_000))  # Bear 85% · 주식 90%
        d = _manager().evaluate_buy(pf, "B1", 100_000, markets=_markets(-20, -20))
        self.assertEqual(d.action, ACTION_REJECT)
        self.assertIn("신규 매수 기각", d.message)

    def test_bear_allows_buy_below_relaxed_cap(self) -> None:
        # 예전 Bear 30%에서는 기각되던 40% 주식도, 완화한 85% 한도에서는 매수 허용
        pf = _portfolio(6_000_000, _pos("C1", 4_000_000))
        d = _manager().evaluate_buy(pf, "B1", 100_000, markets=_markets(-20, -20))
        self.assertEqual(d.action, ACTION_ALLOW)
        self.assertEqual(d.allowed, 100_000)


class RebalanceWorkflowTest(unittest.TestCase):
    """약세장 전환 시 리밸런싱 흐름(한도를 30%로 고정해 알고리즘 검증):
    1) 시황 가중 점수 −20 → Bear → 한도 30%   2) 총자산 1,000만 · 주식 800만 → 목표 300만, 초과 500만
    3) 수익률 낮은 순 B1(−8%) → A1(−2%) → C1(+5%)   4) B1 전량 300만 → 남은 200만 → A1 200주 → 종료(C1 유지)"""

    def setUp(self) -> None:
        self.pf = _portfolio(
            2_000_000,
            _pos("C1", 2_000_000, ret_pct=5.0),
            _pos("A1", 3_000_000, ret_pct=-2.0),
            _pos("B1", 3_000_000, ret_pct=-8.0),
        )
        self.bear = _markets(-20, -20)
        self.mgr = _manager(equity_bear_pct=30.0, equity_panic_pct=30.0)

    def test_sequential_liquidation(self) -> None:
        plan = self.mgr.plan_rebalance(self.pf, self.bear)
        self.assertEqual((plan.limit.limit_pct, plan.target, plan.excess), (30, 3_000_000, 5_000_000))
        self.assertEqual([(s.code, s.qty) for s in plan.sells], [("B1", 300), ("A1", 200)])
        self.assertIn("[Market]", plan.headline)

    def test_already_selling_reduces_excess_and_is_skipped(self) -> None:
        plan = self.mgr.plan_rebalance(self.pf, self.bear, already_selling={"B1": 3_000_000})
        self.assertEqual(plan.excess, 2_000_000)
        self.assertEqual([(s.code, s.qty) for s in plan.sells], [("A1", 200)])

    def test_small_excess_ignored_and_bull_noop(self) -> None:
        self.assertFalse(self.mgr.plan_rebalance(self.pf, _markets(25, 25)).needed)
        self.assertFalse(
            _manager(equity_bear_pct=30.0, equity_panic_pct=30.0, rebalance_min_excess_pct=60.0)
            .plan_rebalance(self.pf, self.bear)
            .needed
        )


if __name__ == "__main__":
    unittest.main()
