"""다계좌(한투·삼증) 합산 포트폴리오 리스크 단위 테스트."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.portfolio_manager import Portfolio, Position
from trading.portfolio_risk import (
    ACTION_ALLOW,
    ACTION_REJECT,
    ACTION_SCALE,
    STATUS_DISABLED,
    STATUS_FALLBACK,
    ExternalPosition,
    PortfolioRiskManager,
    STATUS_OK,
    clear_external_cache,
    format_multi_account_risk_block,
)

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
    "equity_bear_pct": 30.0,
    "rebalance_enabled": True,
    "rebalance_min_excess_pct": 2.0,
    "rebalance_protect_score": 60,
    "rebalance_protect_return_pct": -3.0,
    "rebalance_sector_excess_enabled": True,
    "include_external_accounts": True,
    "sector_include_external": False,
    "external_accounts_scope": ["한투", "삼증"],
    "external_cache_ttl_sec": 180,
    "external_fail_mode": "kiwoom_only",
}

SECTOR = {
    "K1": "반도체",
    "E1": "반도체",
    "E2": "반도체",
    "E3": "반도체",
    "DUP": "반도체",
    "B1": "2차전지",
    "C1": "은행",
    "X1": "기타산업",
}
MARKET = {c: "0" for c in SECTOR}


def _mk(score: int = 25, panic: bool = False) -> SimpleNamespace:
    return SimpleNamespace(score=score, panic=panic, kr_name="코스피")


def _markets(score: int = 25) -> dict:
    return {"0": _mk(score), "10": _mk(score)}


def _pos(code: str, value: int, *, price: int = 10_000, ret_pct: float = 0.0) -> Position:
    qty = max(1, value // price)
    avg = int(price / (1 + ret_pct / 100)) if ret_pct != -100 else price
    return Position(code, f"종목{code}", qty, avg, price, avg * qty, price * qty)


def _portfolio(deposit: int, *positions: Position) -> Portfolio:
    return Portfolio(deposit, sum(p.purchase for p in positions), {p.code: p for p in positions})


def _ext(*rows: tuple[str, float, str, str]) -> list[ExternalPosition]:
    """(code, eval, sector, source)"""
    return [
        ExternalPosition(code=c, name=f"외{c}", sector=s, eval_amount=v, source=src)
        for c, v, s, src in rows
    ]


def _mgr(**over) -> PortfolioRiskManager:
    return PortfolioRiskManager(
        {**CFG, **over},
        sector_of=SECTOR.get,
        market_of=MARKET.get,
    )


class CrossAccountSectorTest(unittest.TestCase):
    def setUp(self) -> None:
        clear_external_cache()

    def test_external_excluded_from_sector_by_default(self) -> None:
        # 키움 현금만 · 타사 반도체 과다해도 섹터 과노출 기각 없음 (기본 타사 제외)
        pf = _portfolio(10_000_000)
        ext = _ext(
            ("E1", 3_000_000, "반도체", "한투"),
            ("E2", 2_000_000, "반도체", "삼증"),
            ("E3", 2_000_000, "반도체", "한투"),
            ("DUP", 1_000_000, "반도체", "삼증"),
        )
        d = _mgr().evaluate_buy(pf, "K1", 100_000, markets=_markets(), ext_positions=ext)
        self.assertNotEqual(d.action, ACTION_REJECT)
        self.assertGreater(d.allowed, 0)

    def test_external_sector_hard_reject_when_enabled(self) -> None:
        # sector_include_external=true 이면 타사 합산으로 REJECT
        pf = _portfolio(10_000_000)
        ext = _ext(
            ("E1", 3_000_000, "반도체", "한투"),
            ("E2", 2_000_000, "반도체", "삼증"),
        )
        d = _mgr(sector_include_external=True).evaluate_buy(
            pf, "K1", 100_000, markets=_markets(), ext_positions=ext
        )
        self.assertEqual(d.action, ACTION_REJECT)
        self.assertIn("반도체", d.message)
        self.assertIn("타사", d.message)

    def test_duplicate_ticker_no_double_count(self) -> None:
        # sector_include_external 켜면 키움+한투 동일 DUP → 종목 수 1, 평가액 합산
        pf = _portfolio(
            97_000_000,
            _pos("DUP", 1_000_000),
            _pos("E1", 1_000_000),
        )
        ext = _ext(("DUP", 1_500_000, "반도체", "한투"))
        mgr = _mgr(sector_include_external=True)
        d = mgr.evaluate_buy(pf, "E2", 100_000, markets=_markets(25), ext_positions=ext)
        self.assertNotEqual(d.action, ACTION_REJECT)
        self.assertIn(d.action, (ACTION_ALLOW, ACTION_SCALE))
        d2 = mgr.evaluate_buy(
            pf, "E3", 100_000, markets=_markets(25), ext_positions=ext, pending=[("E2", 100_000)]
        )
        self.assertEqual(d2.action, ACTION_REJECT)
        self.assertTrue("4종목" in d2.message or "SECTOR_MAX_COUNT" in d2.message)

    def test_equity_headroom_includes_external(self) -> None:
        # Neutral 70%: kiwoom assets 10M (equity 5M) + ext 3M → total_base 13M
        # equity_all=8M → 61.5%, room = 13M*0.7 - 8M = 1.1M
        pf = _portfolio(5_000_000, _pos("C1", 5_000_000))
        ext = _ext(("B1", 3_000_000, "2차전지", "한투"))
        lim = _mgr().exposure_limit(pf, _markets(0), ext_positions=ext)
        self.assertEqual(lim.limit_pct, 70.0)
        self.assertAlmostEqual(lim.total_base, 13_000_000.0)
        self.assertAlmostEqual(lim.ext_eval_total, 3_000_000.0)
        self.assertAlmostEqual(lim.max_additional_buy, 1_100_000.0, delta=1.0)
        d = _mgr().evaluate_buy(pf, "X1", 2_000_000, markets=_markets(0), ext_positions=ext)
        self.assertEqual(d.action, ACTION_SCALE)
        self.assertLessEqual(d.allowed, 1_100_000)
        self.assertGreater(d.allowed, 0)

    def test_plan_rebalance_excludes_external(self) -> None:
        # Bear 30%: total equity high → sell only kiwoom codes
        pf = _portfolio(
            1_000_000,
            _pos("C1", 2_000_000, ret_pct=5.0),
            _pos("B1", 3_000_000, ret_pct=-8.0),
        )
        ext = _ext(("E1", 4_000_000, "반도체", "한투"))
        plan = _mgr().plan_rebalance(
            pf, _markets(-20), score_by_code={"C1": 10, "B1": 10}, ext_positions=ext
        )
        self.assertTrue(plan.needed)
        for s in plan.sells:
            self.assertIn(s.code, pf.positions)
            self.assertNotEqual(s.code, "E1")

    def test_external_missing_or_error_fallback(self) -> None:
        def boom(_scope, _ttl):
            raise RuntimeError("quote down")

        mgr = PortfolioRiskManager(
            CFG, sector_of=SECTOR.get, market_of=MARKET.get, external_loader=boom
        )
        pf = _portfolio(10_000_000, _pos("C1", 1_000_000))
        d = mgr.evaluate_buy(pf, "B1", 100_000, markets=_markets(25))
        self.assertEqual(d.external_sync_status, STATUS_FALLBACK)
        self.assertNotEqual(d.action, ACTION_REJECT)  # fail-open, order not blocked by missing ext

    def test_include_external_disabled(self) -> None:
        pf = _portfolio(10_000_000)  # empty equity
        ext = _ext(("E1", 9_000_000, "반도체", "한투"))

        def loader(_scope, _ttl):
            return ext, STATUS_OK

        # disabled → loader 미호출, 키움만
        d = PortfolioRiskManager(
            {**CFG, "include_external_accounts": False},
            sector_of=SECTOR.get,
            market_of=MARKET.get,
            external_loader=loader,
        ).evaluate_buy(pf, "K1", 100_000, markets=_markets(25))
        self.assertEqual(d.external_sync_status, STATUS_DISABLED)
        self.assertEqual(d.action, ACTION_ALLOW)

        # sector_include_external 켠 경우 타사 과노출 → REJECT
        d2 = _mgr(sector_include_external=True).evaluate_buy(
            pf, "K1", 100_000, markets=_markets(25), ext_positions=ext
        )
        self.assertEqual(d2.action, ACTION_REJECT)

    def test_report_format_no_emoji(self) -> None:
        text = format_multi_account_risk_block(
            kiwoom_assets=12_000_000,
            ext_eval_total=8_000_000,
            total_base=20_000_000,
            equity_pct=68.5,
            limit_pct=70.0,
            room=300_000,
            sector="반도체",
            sector_count=3,
            sector_pct=31.2,
            hard_pct=30.0,
            verdict="REJECT (다계좌 합산 섹터 상한 초과)",
        )
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("* 기준 자산:", text)
        self.assertIn("> 판정:", text)
        self.assertNotIn("⚠", text)
        self.assertNotIn("✅", text)


class CollectExternalFallbackTest(unittest.TestCase):
    def test_collect_fail_open(self) -> None:
        clear_external_cache()
        from trading import portfolio_risk as pr

        with mock.patch.object(pr, "_positions_from_hantu", side_effect=RuntimeError("x")):
            with mock.patch.object(pr, "_positions_from_samsung", side_effect=RuntimeError("y")):
                pos, status = pr._collect_external_positions(["한투", "삼증"], 0, sector_of=SECTOR.get)
        self.assertEqual(pos, [])
        self.assertEqual(status, STATUS_FALLBACK)


if __name__ == "__main__":
    unittest.main()
