"""약한 본점수 extras 호재 캡 · 차트/수급 극단 괴리 가드 단위 테스트."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.recm_total import TotalResult, format_score_divergence_report
from trading import total_score as ts


_CFG = {
    "extras_cap_when_weak_core": 10,
    "divergence_min_component": 35,
    "divergence_total_cap": 62,
}


class ExtrasCapTest(unittest.TestCase):
    def test_weak_core_caps_positive_extras(self) -> None:
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG):
            br = ts.calculate_total_score(
                35,
                25,
                sector_100=50,
                market_100=50,
                liquidity=50,
                event_catalyst=50,
                extras=25,
            )
        self.assertLess(br.core_100, ts.CORE_GUARD)
        self.assertEqual(br.extras, 10)
        self.assertEqual(br.extras_capped, 15)
        self.assertTrue(any("호재 상한" in r for r in br.reasons))
        uncapped = round(br.weighted + 25)
        self.assertEqual(br.total, round(br.weighted + 10))
        self.assertLess(br.total, uncapped)

    def test_negative_extras_fully_applied(self) -> None:
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG):
            br = ts.calculate_total_score(
                35,
                25,
                sector_100=50,
                market_100=50,
                liquidity=50,
                event_catalyst=50,
                extras=-20,
            )
        self.assertLess(br.core_100, ts.CORE_GUARD)
        self.assertEqual(br.extras, -20)
        self.assertEqual(br.extras_capped, 0)
        self.assertEqual(br.total, round(br.weighted - 20))
        self.assertFalse(any("호재 상한" in r for r in br.reasons))

    def test_strong_core_no_extras_cap(self) -> None:
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG):
            br = ts.calculate_total_score(
                80,
                80,
                sector_100=50,
                market_100=50,
                liquidity=50,
                event_catalyst=50,
                extras=25,
            )
        self.assertGreaterEqual(br.core_100, ts.CORE_GUARD)
        self.assertEqual(br.extras, 25)
        self.assertEqual(br.extras_capped, 0)
        self.assertEqual(br.total, round(br.weighted + 25))


class DivergenceGuardTest(unittest.TestCase):
    def test_extreme_divergence_caps_total(self) -> None:
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG):
            br = ts.calculate_total_score(
                30,
                90,
                sector_100=50,
                market_100=50,
                liquidity=50,
                event_catalyst=50,
                extras=0,
            )
        self.assertTrue(br.divergence_guarded)
        # 차트 30은 25~35 테이퍼 구간. 수급 90 우세축 보정 상한은 70.0
        cap = ts._divergence_cap_limit(30, 90, {**_CFG, "divergence_soft_band": 10.0, "divergence_strong_pillar_bonus": 6.0, "divergence_strong_pillar_min": 85.0})
        self.assertAlmostEqual(cap or 0, 70.0)
        self.assertLessEqual(br.total, 70)
        self.assertEqual(br.total, min(round(br.weighted), 70))
        self.assertTrue(any("극단 괴리" in r for r in br.reasons))

    def test_divergence_cap_zero_disabled(self) -> None:
        cfg = {**_CFG, "divergence_total_cap": 0}
        with mock.patch("utils.settings.get_total_score_settings", return_value=cfg):
            br = ts.calculate_total_score(
                30,
                90,
                sector_100=50,
                market_100=50,
                liquidity=50,
                event_catalyst=50,
                extras=0,
            )
        self.assertFalse(br.divergence_guarded)
        self.assertGreater(br.total, 62)
        self.assertEqual(br.total, round(br.weighted))

    def test_panic_takes_lower_cap(self) -> None:
        with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG), mock.patch(
            "trading.total_score._panic_cap", return_value=50
        ):
            br = ts.calculate_total_score(
                30,
                90,
                sector_100=50,
                market_100=50,
                liquidity=50,
                event_catalyst=50,
                extras=0,
                panic=True,
            )
        self.assertTrue(br.divergence_guarded)
        self.assertEqual(br.total, 50)


class SettingsFallbackTest(unittest.TestCase):
    def test_missing_keys_default(self) -> None:
        from utils.settings import get_total_score_settings

        with mock.patch(
            "utils.settings.load_settings",
            return_value={"total_score": {"weights": dict(ts.DEFAULT_WEIGHTS)}},
        ):
            cfg = get_total_score_settings()
        self.assertEqual(cfg["extras_cap_when_weak_core"], 10)
        self.assertEqual(cfg["divergence_min_component"], 35)
        self.assertEqual(cfg["divergence_total_cap"], 62)


class ReportFormatTest(unittest.TestCase):
    def test_divergence_report(self) -> None:
        item = SimpleNamespace(
            chart=SimpleNamespace(code="005930", name="삼성전자", raw_total=30),
            sd=SimpleNamespace(total=90),
            news_pts=0,
            news=None,
            news_blocked=False,
            catalyst=None,
        )

        def _br():
            with mock.patch("utils.settings.get_total_score_settings", return_value=_CFG):
                return ts.calculate_total_score(
                    30, 90, sector_100=50, market_100=50, liquidity=50, event_catalyst=50
                )

        item.score_breakdown = _br  # type: ignore[attr-defined]
        item.total = _br().total
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        text = format_score_divergence_report(result)
        self.assertIn("[1] 종합 점수 괴리 및 호재 상한 검증", text)
        self.assertIn("가중치 합계: 1.00", text)
        self.assertIn("삼성전자(005930)", text)
        self.assertIn("외다리 수급 추격 방지 완료", text)


if __name__ == "__main__":
    unittest.main()
