"""종합점수 괴리 가드 연속 테이퍼 단위 테스트."""

from __future__ import annotations

import math
import re
import unittest
from unittest import mock

from trading import total_score as ts
from trading.total_score import (
    _divergence_cap_limit,
    calculate_total_score,
    format_divergence_taper_summary,
)
from trading.weight_config import WEIGHT_TOL


_CFG = {
    "extras_cap_when_weak_core": 10,
    "divergence_min_component": 35.0,
    "divergence_total_cap": 62.0,
    "divergence_soft_band": 10.0,
    "divergence_strong_pillar_bonus": 6.0,
    "divergence_strong_pillar_min": 85.0,
    "core_guard": 65.0,
    "sector_guard_factor": 0.5,
}

_KW = dict(sector_100=50, market_100=50, liquidity=50, event_catalyst=50, extras=0)
_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


class SmoothDivergenceTest(unittest.TestCase):
    def test_no_cap_when_min_component_at_or_above_35(self) -> None:
        self.assertIsNone(_divergence_cap_limit(35, 80, _CFG))
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG):
            br = calculate_total_score(35, 80, **_KW)
        self.assertFalse(br.divergence_guarded)
        self.assertEqual(br.total, round(br.weighted))

    def test_severe_divergence_keeps_strict_62_cap(self) -> None:
        self.assertAlmostEqual(_divergence_cap_limit(24, 95, _CFG) or 0, 62.0)
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG):
            br = calculate_total_score(24, 95, **_KW)
        self.assertTrue(br.divergence_guarded)
        self.assertLessEqual(br.total, 62)
        if round(br.weighted) > 62:
            self.assertEqual(br.total, 62)

    def test_taper_smoothly_scales_between_25_and_35(self) -> None:
        # chart=30, supply=70 → t=0.5, bonus=0 → cap 67.0
        self.assertAlmostEqual(_divergence_cap_limit(30, 70, _CFG) or 0, 67.0)

    def test_strong_pillar_bonus_above_85(self) -> None:
        # chart=32, supply=92 → t=0.7, bonus=6 → cap 73.2
        self.assertAlmostEqual(_divergence_cap_limit(32, 92, _CFG) or 0, 73.2)

    def test_panic_cap_always_takes_precedence(self) -> None:
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG), mock.patch(
            "trading.total_score._panic_cap", return_value=50
        ):
            br = calculate_total_score(32, 92, panic=True, **_KW)
        self.assertTrue(br.divergence_guarded)
        self.assertLessEqual(br.total, 50)
        self.assertEqual(br.total, min(round(br.weighted), 50))

    def test_soft_band_zero_matches_legacy_cliff(self) -> None:
        cfg = {**_CFG, "divergence_soft_band": 0}
        self.assertAlmostEqual(_divergence_cap_limit(34, 90, cfg) or 0, 62.0)
        with mock.patch("utils.settings.get_total_score_settings", return_value=cfg):
            br = calculate_total_score(34, 90, **_KW)
        self.assertTrue(br.divergence_guarded)
        self.assertLessEqual(br.total, 62)
        if round(br.weighted) > 62:
            self.assertEqual(br.total, 62)

    def test_weights_sum_to_one_invariant(self) -> None:
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG):
            br = calculate_total_score(32, 92, **_KW)
        total_w = (
            br.w_supply + br.w_chart + br.w_sector + br.w_market + br.w_liquidity + br.w_event
        )
        self.assertTrue(math.isclose(total_w, 1.0, abs_tol=1e-9))
        self.assertTrue(math.isclose(sum(br.base_weights.values()), 1.0, abs_tol=WEIGHT_TOL))

    def test_summary_and_formula_emoji_free(self) -> None:
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG):
            br = calculate_total_score(32, 92, **_KW)
        text = format_divergence_taper_summary(_CFG)
        blob = "\n".join([text, br.formula, br.weight_line])
        self.assertIn("====================", text)
        self.assertIn("[1] 종합점수 괴리 가드 연속 테이퍼 요약", text)
        self.assertIn("* 적용 구간:", text)
        self.assertIn("- 눌림목 예시:", text)
        self.assertIn("73.2", text)
        self.assertIn("- 부실 괴리:", text)
        self.assertIn("> 요약:", text)
        self.assertIsNone(_EMOJI.search(blob))

    def test_invalid_soft_band_reverts_to_legacy_cliff(self) -> None:
        cfg = {**_CFG, "divergence_soft_band": "bad"}
        self.assertAlmostEqual(_divergence_cap_limit(34, 90, cfg) or 0, 62.0)
        self.assertIsNone(_divergence_cap_limit(20, 90, {**_CFG, "divergence_total_cap": 0}))


if __name__ == "__main__":
    unittest.main()
