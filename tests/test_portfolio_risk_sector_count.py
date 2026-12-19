"""포트폴리오 리스크 — 섹터 종목수 soft/hard · 더스트 리밸런싱 · 청산 우선순위.
python -m unittest tests.test_portfolio_risk_sector_count
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from trading.portfolio_manager import Portfolio, Position
from trading.portfolio_risk import (
    ACTION_ALLOW,
    ACTION_REJECT,
    ACTION_SCALE,
    ExternalPosition,
    PortfolioRiskManager,
    _liquidation_key,
    format_multi_account_risk_block,
)

CFG = {
    "enabled": True,
    "sector_max_count": 3,
    "sector_count_enforce_above_pct": 0.0,
    "sector_soft_count": 2,
    "sector_soft_scale": 0.6,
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
    "rebalance_min_sell_krw": 100000,
    "rebalance_protect_score": 60,
    "rebalance_protect_return_pct": -3.0,
    "rebalance_sector_excess_enabled": True,
    "include_external_accounts": True,
    "sector_include_external": False,
}

SECTOR = {
    "A1": "반도체",
    "A2": "반도체",
    "A3": "반도체",
    "A4": "반도체",
    "B1": "2차전지",
    "U1": "미분류",
    "U2": "",
}


def _mk(score: int = 25) -> SimpleNamespace:
    return SimpleNamespace(score=score, panic=False, kr_name="코스피")


BULL = {"0": _mk(25), "10": _mk(25)}


def _pos(code: str, value: int, *, price: int = 10_000, ret_pct: float = 0.0) -> Position:
    qty = max(1, value // price)
    avg = int(price / (1 + ret_pct / 100)) if ret_pct != -100 else price
    return Position(code, f"종목{code}", qty, avg, price, avg * qty, price * qty)


def _portfolio(deposit: int, *positions: Position) -> Portfolio:
    return Portfolio(deposit, sum(p.purchase for p in positions), {p.code: p for p in positions})


def _manager(**over) -> PortfolioRiskManager:
    return PortfolioRiskManager({**CFG, **over}, sector_of=SECTOR.get, market_of=lambda _c: "0")


class SectorCountGateTest(unittest.TestCase):
    def test_sector_max_count_rejects_fourth_ticker(self) -> None:
        pf = _portfolio(
            70_000_000,
            _pos("A1", 1_000_000),
            _pos("A2", 1_000_000),
            _pos("A3", 1_000_000),
        )
        d = _manager().evaluate_buy(pf, "A4", 1_000_000, markets=BULL)
        self.assertEqual(d.action, ACTION_REJECT)
        self.assertIn("SECTOR_MAX_COUNT", d.message)

    def test_sector_soft_count_scales_third_ticker(self) -> None:
        pf = _portfolio(98_000_000, _pos("A1", 1_000_000), _pos("A2", 1_000_000))
        d = _manager().evaluate_buy(pf, "A3", 1_000_000, markets=BULL)
        self.assertEqual(d.action, ACTION_SCALE)
        self.assertEqual(d.allowed, 600_000)
        self.assertIn("SECTOR_SOFT_COUNT", d.message)

    def test_scale_in_same_ticker_not_blocked_by_count(self) -> None:
        pf = _portfolio(
            70_000_000,
            _pos("A1", 1_000_000),
            _pos("A2", 1_000_000),
            _pos("A3", 1_000_000),
        )
        d = _manager().evaluate_buy(pf, "A1", 500_000, markets=BULL)
        self.assertNotEqual(d.action, ACTION_REJECT)
        self.assertNotIn("SECTOR_MAX_COUNT", d.message)

    def test_external_accounts_excluded_when_flag_false(self) -> None:
        pf = _portfolio(98_000_000, _pos("A1", 1_000_000), _pos("A2", 1_000_000))
        ext = [
            ExternalPosition("AX", "외부1", "반도체", 1_000_000, "한투"),
        ]
        # 키움 2종 + 외부 1종 이지만 sector_include_external=False → 카운트 2 → soft만
        d = _manager(sector_include_external=False).evaluate_buy(
            pf, "A3", 1_000_000, markets=BULL, ext_positions=ext
        )
        self.assertEqual(d.action, ACTION_SCALE)
        self.assertNotIn("SECTOR_MAX_COUNT", d.message)

        # 외부 포함 시 카운트 3 → 4번째 신규 기각
        d2 = _manager(sector_include_external=True).evaluate_buy(
            pf, "A4", 1_000_000, markets=BULL, ext_positions=ext
        )
        self.assertEqual(d2.action, ACTION_REJECT)
        self.assertIn("SECTOR_MAX_COUNT", d2.message)

    def test_unknown_sector_skips_count_gate(self) -> None:
        pf = _portfolio(
            70_000_000,
            _pos("U1", 1_000_000),
            _pos("U2", 1_000_000),
            _pos("A1", 1_000_000),
        )
        d = _manager().evaluate_buy(pf, "U1", 500_000, markets=BULL)
        self.assertNotIn("SECTOR_MAX_COUNT", d.message)

    def test_sector_max_count_disabled_when_non_positive(self) -> None:
        pf = _portfolio(
            70_000_000,
            _pos("A1", 1_000_000),
            _pos("A2", 1_000_000),
            _pos("A3", 1_000_000),
        )
        d = _manager(sector_max_count=0).evaluate_buy(pf, "A4", 1_000_000, markets=BULL)
        self.assertNotIn("SECTOR_MAX_COUNT", d.message)


class LiquidationAndDustTest(unittest.TestCase):
    def test_liquidation_key_sorts_low_score_and_losers_first(self) -> None:
        low = _pos("L1", 1_000_000, ret_pct=-5.0)
        mid = _pos("M1", 2_000_000, ret_pct=-1.0)
        high = _pos("H1", 3_000_000, ret_pct=5.0)
        missing_score = _pos("X1", 1_500_000, ret_pct=0.0)
        keys = [
            _liquidation_key(low, 10),
            _liquidation_key(mid, 40),
            _liquidation_key(high, 80),
            _liquidation_key(missing_score, 50),
        ]
        ordered = sorted(keys)
        self.assertEqual(ordered[0][0], 10)
        self.assertLess(ordered[0][1], ordered[1][1] if ordered[1][0] == ordered[0][0] else 10**9)
        self.assertEqual(ordered[-1][0], 80)
        # 코드 타이브레이커 존재
        self.assertEqual(len(keys[0]), 4)

    def test_rebalance_skips_dust_leg_below_min_krw(self) -> None:
        # 초과 리밸런싱이 필요하지만 최우선 소액 포지션(<100,000원)은 dust skip
        pf = _portfolio(
            2_000_000,
            _pos("B1", 80_000, price=8_000, ret_pct=-8.0),
            _pos("A1", 3_000_000, ret_pct=-2.0),
            _pos("A2", 4_000_000, ret_pct=5.0),
        )
        mgr = _manager(
            equity_bear_pct=30.0,
            equity_panic_pct=30.0,
            rebalance_min_sell_krw=100000,
            rebalance_min_excess_pct=0.5,
        )
        plan = mgr.plan_rebalance(pf, {"0": _mk(-20), "10": _mk(-20)})
        self.assertTrue(plan.needed)
        self.assertGreaterEqual(plan.skipped_dust, 1)
        self.assertNotIn("B1", [s.code for s in plan.sells])

    def test_zero_asset_and_external_error_fail_safe(self) -> None:
        def boom(*_a, **_k):
            raise RuntimeError("external down")

        mgr = PortfolioRiskManager(
            {**CFG, "include_external_accounts": True},
            sector_of=SECTOR.get,
            market_of=lambda _c: "0",
            external_loader=boom,
        )
        pf = Portfolio(0, 0, {})
        d = mgr.evaluate_buy(pf, "A1", 100_000, markets=BULL)
        self.assertEqual(d.action, ACTION_ALLOW)
        plan = mgr.plan_rebalance(pf, BULL)
        self.assertFalse(plan.needed)

    def test_risk_block_emoji_free(self) -> None:
        text = format_multi_account_risk_block(
            kiwoom_assets=10_000_000,
            ext_eval_total=1_000_000,
            total_base=11_000_000,
            equity_pct=55.0,
            limit_pct=70.0,
            room=1_650_000,
            sector="반도체",
            sector_count=3,
            sector_max_count=3,
            sector_pct=28.0,
            hard_pct=30.0,
            skipped_dust=1,
            sector_include_external=False,
            verdict="OK",
            detail="요약: 동일 섹터 다종목 쏠림 차단 및 최소 거래비용 리밸런싱 적용 완료",
        )
        for ch in text:
            self.assertFalse(ord(ch) > 0x1F300 and ord(ch) < 0x1FAFF)
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("*", text)
        self.assertIn("-", text)
        self.assertIn(">", text)
        self.assertIn("sector_include_external=False", text)
        self.assertIn("더스트", text)


if __name__ == "__main__":
    unittest.main()
