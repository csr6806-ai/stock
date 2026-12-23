"""자동매수 복합 감액 0.75/0.50/0.25 세분화.

python -m unittest tests.test_auto_buy_tiered_soften
"""

from __future__ import annotations

import re
import unittest

from trading.auto_buy import (
    BuyCandidate,
    _record_entry_soft,
    _record_soften,
    _resolve_entry_soft_scale,
    _resolve_gemini_border_scale,
    _resolve_sector_crowd_scale,
    _resolve_stale_signal_scale,
    evaluate_compound_soften,
    format_tiered_soften_report,
)


_CFG = {
    "tiered_soften_enabled": True,
    "soften_tier_mild": 0.75,
    "soften_tier_mid": 0.50,
    "soften_tier_severe": 0.25,
    "gemini_caution_high_score": 75.0,
    "gemini_reject_mid_score": 70.0,
    "gemini_reject_soften": True,
    "stale_mild_ratio_max": 1.5,
    "stale_mid_ratio_max": 2.5,
    "entry_soft_severe_count": 3,
    "entry_soft_drift_mid_ratio": 0.7,
    "buy_stale_scale": 0.5,
    "near_miss_scale": 0.5,
    "preflight_soft_scale": 0.5,
    "max_soften_flags": 4,
    "min_combined_scale": 0.20,
    "orthogonal_soften_flags": ["GEMINI_BORDER"],
    "soften_count_exclude_tags": ["SECTOR_CROWD"],
}


def _cand(**kwargs) -> BuyCandidate:
    base = dict(rank=1, code="005930", name="삼성전자", score=78, sd_score=60, avg_value=1000.0, stop=50000)
    base.update(kwargs)
    return BuyCandidate(**base)


class TieredScaleTest(unittest.TestCase):
    def test_gemini_border_tiers(self) -> None:
        self.assertAlmostEqual(_resolve_gemini_border_scale("CAUTION", 78, 50, _CFG), 0.75)
        self.assertAlmostEqual(_resolve_gemini_border_scale("CAUTION", 65, 50, _CFG), 0.50)
        self.assertAlmostEqual(_resolve_gemini_border_scale("REJECT", 72, 50, _CFG), 0.50)
        self.assertAlmostEqual(_resolve_gemini_border_scale("REJECT", 62, 50, _CFG), 0.25)
        self.assertAlmostEqual(_resolve_gemini_border_scale("APPROVE", 80, 50, _CFG), 1.00)

    def test_stale_signal_tiers(self) -> None:
        self.assertAlmostEqual(_resolve_stale_signal_scale(800, 900, _CFG), 1.00)
        self.assertAlmostEqual(_resolve_stale_signal_scale(1000, 900, _CFG), 0.75)
        self.assertAlmostEqual(_resolve_stale_signal_scale(1800, 900, _CFG), 0.50)
        self.assertAlmostEqual(_resolve_stale_signal_scale(2500, 900, _CFG), 0.25)
        self.assertAlmostEqual(_resolve_stale_signal_scale(None, 900, _CFG), 1.00)  # type: ignore[arg-type]
        self.assertAlmostEqual(_resolve_stale_signal_scale(-10, 900, _CFG), 1.00)

    def test_sector_crowd_tiers(self) -> None:
        self.assertAlmostEqual(_resolve_sector_crowd_scale(0, _CFG), 1.00)
        self.assertAlmostEqual(_resolve_sector_crowd_scale(1, _CFG), 0.75)
        self.assertAlmostEqual(_resolve_sector_crowd_scale(2, _CFG), 0.50)
        self.assertAlmostEqual(_resolve_sector_crowd_scale(3, _CFG), 0.25)
        self.assertAlmostEqual(_resolve_sector_crowd_scale(5, _CFG), 0.25)

    def test_entry_soft_tiers(self) -> None:
        self.assertAlmostEqual(_resolve_entry_soft_scale([], cfg=_CFG), 1.00)
        self.assertAlmostEqual(_resolve_entry_soft_scale(["NEAR_MISS_SPREAD"], cfg=_CFG), 0.75)
        self.assertAlmostEqual(
            _resolve_entry_soft_scale(
                ["PREFLIGHT_DRIFT"],
                drift_pct=0.7,
                preflight_max_drift_pct=1.0,
                cfg=_CFG,
            ),
            0.75,
        )
        self.assertAlmostEqual(
            _resolve_entry_soft_scale(["NEAR_MISS_LIQ", "NEAR_MISS_RR"], cfg=_CFG),
            0.50,
        )
        self.assertAlmostEqual(
            _resolve_entry_soft_scale(
                ["NEAR_MISS_LIQ", "NEAR_MISS_RR", "NEAR_MISS_BOOK"],
                cfg=_CFG,
            ),
            0.50,
        )

    def test_record_entry_soft_does_not_relax(self) -> None:
        c = _cand()
        _record_entry_soft(c, 0.50, ["NEAR_MISS_LIQ"])
        _record_entry_soft(c, 0.75, ["NEAR_MISS_RR"])
        self.assertAlmostEqual(c.scale_factors["ENTRY_SOFT"], 0.50)

    def test_non_multiplied_combo_and_severe_passes_floor(self) -> None:
        mild = _cand()
        _record_soften(mild, "GEMINI_BORDER", 0.75)
        _record_entry_soft(mild, 0.75, ["NEAR_MISS_SPREAD"])
        allowed, combined, code = evaluate_compound_soften(mild, _CFG)
        self.assertTrue(allowed)
        self.assertEqual(code, "")
        self.assertAlmostEqual(combined, 0.75)

        severe = _cand(score=62)
        _record_soften(severe, "GEMINI_BORDER", 0.25)
        _record_entry_soft(severe, 0.75, ["NEAR_MISS_SPREAD"])
        allowed, combined, code = evaluate_compound_soften(severe, _CFG)
        self.assertTrue(allowed)
        self.assertEqual(code, "")
        self.assertAlmostEqual(combined, 0.25)

    def test_disabled_keeps_flat_half(self) -> None:
        cfg = {**_CFG, "tiered_soften_enabled": False}
        self.assertAlmostEqual(_resolve_gemini_border_scale("CAUTION", 78, 50, cfg), 0.5)
        self.assertAlmostEqual(_resolve_gemini_border_scale("REJECT", 62, 50, cfg), 0.5)
        self.assertAlmostEqual(_resolve_stale_signal_scale(2500, 900, cfg), 0.5)
        self.assertAlmostEqual(_resolve_sector_crowd_scale(1, cfg), 0.5)
        self.assertAlmostEqual(_resolve_entry_soft_scale(["NEAR_MISS_SPREAD"], cfg=cfg), 0.5)

    def test_tier_report_is_emoji_free(self) -> None:
        c = _cand()
        c.scale_factors = {"GEMINI_BORDER": 0.75, "ENTRY_SOFT": 0.75}
        c.soften_details = ["GEMINI_CAUTION_HIGH:0.75", "ENTRY_SOFT_SINGLE:0.75", "NEAR_MISS_SPREAD"]
        report = format_tiered_soften_report([c], _CFG)
        self.assertIn("[1] 복합 감액 등급 적용 내역", report)
        self.assertIn("최종 배율 75% (0.75)", report)
        self.assertIn("AI 매수 경계", report)
        self.assertIn("진입 필터 근접 완화", report)
        self.assertIn("AI 주의 · 75점 이상", report)
        self.assertIn("진입 근접 1개", report)
        self.assertNotIn("GEMINI_BORDER", report)
        self.assertNotIn("ENTRY_SOFT", report)
        self.assertIn("비곱셈 최소 배율 원칙 적용", report)
        emoji = re.compile("[\U0001F300-\U0001F9FF\U00002600-\U000027BF\U0001F600-\U0001F64F]+")
        self.assertIsNone(emoji.search(report))


if __name__ == "__main__":
    unittest.main()
