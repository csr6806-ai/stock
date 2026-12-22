"""매수 과잉필터 완화 — 이중벌점·섹터 종목수 게이트·강세장 soft 보정.
python -m unittest tests.test_anti_overfilter_gates
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading.auto_buy import (
    BuyCandidate,
    _record_soften,
    evaluate_compound_soften,
    format_anti_overfilter_summary,
    record_buy_skip_event,
)
from trading.entry_guard import (
    SOURCE_AUTO,
    GuardCheck,
    GuardResult,
    recover_bull_soft_scale,
    soften_auto_guard,
)
from trading.portfolio_manager import Portfolio, Position
from trading.portfolio_risk import ACTION_REJECT, PortfolioRiskManager

_EMOJI = re.compile("[\U0001F300-\U0001F9FF\U00002600-\U000027BF\U0001F600-\U0001F64F]+")


def _cand(**kwargs) -> BuyCandidate:
    base = dict(rank=1, code="005930", name="삼성전자", score=70, sd_score=60, avg_value=1000.0, stop=50000)
    base.update(kwargs)
    return BuyCandidate(**base)


def _soften_cfg(**overrides) -> dict:
    base = {
        "max_soften_flags": 2,
        "min_combined_scale": 0.30,
        "soften_hard_skip_score_below": 72.0,
        "soften_count_exclude_tags": ["SECTOR_CROWD"],
        "orthogonal_soften_flags": ["GEMINI_BORDER"],
    }
    base.update(overrides)
    return base


def _pos(code: str, value: int) -> Position:
    price = 10_000
    qty = max(1, value // price)
    return Position(code, f"종목{code}", qty, price, price, price * qty, price * qty)


def _portfolio(deposit: int, *positions: Position) -> Portfolio:
    return Portfolio(deposit, sum(p.purchase for p in positions), {p.code: p for p in positions})


def _mk() -> SimpleNamespace:
    return SimpleNamespace(score=25, panic=False, kr_name="코스피")


BULL = {"0": _mk(), "10": _mk()}
SECTOR = {f"A{i}": "반도체" for i in range(1, 6)}


class CompoundSoftenAntiOverfilterTest(unittest.TestCase):
    def test_sector_crowd_excluded_from_soften_flag_count(self) -> None:
        c = _cand(score=70)
        _record_soften(c, "SECTOR_CROWD", 0.8)
        _record_soften(c, "STALE_SIGNAL", 0.7)
        allowed, combined, code = evaluate_compound_soften(c, _soften_cfg(max_soften_flags=1))
        self.assertTrue(allowed)
        self.assertEqual(code, "")
        self.assertAlmostEqual(combined, 0.7)

    def test_high_score_overrides_compound_flag_limit(self) -> None:
        c = _cand(score=75)
        _record_soften(c, "STALE_SIGNAL", 0.70)
        _record_soften(c, "BASKET_SOFT", 0.70)
        _record_soften(c, "TRANCHE_SOFT", 0.68)
        allowed, combined, code = evaluate_compound_soften(c, _soften_cfg())
        self.assertTrue(allowed)
        self.assertEqual(code, "SOFTEN_OVERRIDE_HIGH_SCORE")
        self.assertGreaterEqual(combined, 0.20)
        self.assertAlmostEqual(combined, 0.68)

    def test_low_combined_scale_still_skips(self) -> None:
        c = _cand(score=80)
        _record_soften(c, "STALE_SIGNAL", 0.60)
        _record_soften(c, "BASKET_SOFT", 0.15)
        _record_soften(c, "TRANCHE_SOFT", 0.80)
        allowed, combined, code = evaluate_compound_soften(c, _soften_cfg())
        self.assertFalse(allowed)
        self.assertEqual(code, "MIN_COMBINED_SCALE")
        self.assertAlmostEqual(combined, 0.15)

    def test_stacked_mild_scales_do_not_multiply_below_floor(self) -> None:
        c = _cand(score=57)
        _record_soften(c, "STALE_SIGNAL", 0.50)
        _record_soften(c, "BASKET_SOFT", 0.50)
        allowed, combined, code = evaluate_compound_soften(c, _soften_cfg())
        self.assertTrue(allowed)
        self.assertEqual(code, "")
        self.assertAlmostEqual(combined, 0.50)


class SectorCountExposureTest(unittest.TestCase):
    def _mgr(self, **over) -> PortfolioRiskManager:
        cfg = {
            "enabled": True,
            "sector_max_count": 3,
            "sector_soft_count": 2,
            "sector_soft_scale": 0.7,
            "sector_count_enforce_above_pct": 15.0,
            "sector_hard_pct": 40.0,
            "sector_soft_pct": 35.0,
            "sector_soft2_pct": 38.0,
            "bull_min_score": 20,
            "bear_max_score": -15,
            "equity_bull_pct": 100.0,
            "equity_neutral_pct": 100.0,
            "equity_bear_pct": 100.0,
            "equity_panic_pct": 100.0,
            "include_external_accounts": False,
        }
        cfg.update(over)
        return PortfolioRiskManager(cfg, sector_of=SECTOR.get, market_of=lambda _c: "0")

    def test_sector_count_bypassed_below_exposure_pct(self) -> None:
        # 4종 · 섹터 약 11.4% : 보유 3종 2,850,000 + 현금으로 총자산 맞춤
        held = (_pos("A1", 950_000), _pos("A2", 950_000), _pos("A3", 950_000))
        total = 25_000_000
        deposit = total - sum(p.evaluation for p in held)
        pf = _portfolio(deposit, *held)
        d = self._mgr().evaluate_buy(pf, "A4", 200_000, markets=BULL)
        self.assertNotEqual(d.action, ACTION_REJECT)
        self.assertNotIn("SECTOR_MAX_COUNT", d.message)
        self.assertIn("SECTOR_COUNT_BYPASS_LOW_PCT", d.message)

    def test_sector_count_enforced_above_exposure_pct(self) -> None:
        held = (_pos("A1", 600_000), _pos("A2", 600_000), _pos("A3", 600_000))
        total = 10_000_000
        deposit = total - sum(p.evaluation for p in held)
        pf = _portfolio(deposit, *held)
        d = self._mgr().evaluate_buy(pf, "A4", 200_000, markets=BULL)
        self.assertEqual(d.action, ACTION_REJECT)
        self.assertIn("SECTOR_MAX_COUNT", d.message)


class BullRegimeAndAuditTest(unittest.TestCase):
    def test_bull_regime_soft_recovery_never_weakens_hard_blocks(self) -> None:
        recovered = recover_bull_soft_scale(0.5, regime="BULL", score=70, cfg={"soften_bull_regime_bonus_scale": 1.15})
        self.assertAlmostEqual(recovered, 0.575)
        capped = recover_bull_soft_scale(0.95, regime="Strong Bull", score=80, cfg={"soften_bull_regime_bonus_scale": 1.15})
        self.assertEqual(capped, 1.0)
        plain = recover_bull_soft_scale(0.5, regime="Bear", score=80, cfg={"soften_bull_regime_bonus_scale": 1.15})
        self.assertAlmostEqual(plain, 0.5)

        result = GuardResult("005930", "삼성전자", 70000, SOURCE_AUTO)
        result.checks.append(GuardCheck("vi", "VI", False, "VI 발동", severe=True))
        result.checks.append(GuardCheck("plan", "손익비", False, "MIN_RR", severe=True))
        soften_auto_guard(result, {"auto_soften": True}, regime="BULL", score=80)
        self.assertEqual(result.verdict, "block")
        self.assertTrue(all(chk.ok is False for chk in result.checks))

    def test_skip_audit_oserror_fail_safe(self) -> None:
        with mock.patch.object(Path, "open", side_effect=OSError("denied")):
            with mock.patch("builtins.print") as printed:
                ok = record_buy_skip_event(
                    code="005930",
                    score=70,
                    ref_price=70000,
                    reason_code="MIN_COMBINED_SCALE",
                    path=Path("/tmp/buy_skip_audit_test.jsonl"),
                )
        self.assertFalse(ok)
        self.assertTrue(any("[WARN]" in str(call) for call in printed.call_args_list))

    def test_anti_overfilter_report_emoji_free(self) -> None:
        c = _cand()
        _record_soften(c, "SECTOR_CROWD", 0.8)
        c.note = "SOFTEN_OVERRIDE_HIGH_SCORE"
        report = format_anti_overfilter_summary([c])
        self.assertIsNone(_EMOJI.search(report))
        self.assertIn("====================", report)
        self.assertIn("[1]", report)
        self.assertIn("*", report)
        self.assertIn("-", report)
        self.assertIn(">", report)


if __name__ == "__main__":
    unittest.main()
