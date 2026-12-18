"""진입 가드 재무(PER/PBR/ROE/시총/250일) · 신용비율 단위 테스트."""

from __future__ import annotations

import unittest
from unittest import mock

from trading.entry_guard import (
    SOURCE_AUTO,
    GuardResult,
    _extract_ka10001_fundamentals,
    _parse_float,
    check_credit_ratio,
    check_fundamentals,
    clear_fundamental_caches,
    fetch_credit_cached,
    soften_auto_guard,
)


_CFG = {
    "fundamental_guard_enabled": True,
    "fundamental_cache_sec": 3600,
    "min_market_cap_bil": 100.0,
    "hard_min_market_cap_bil": 30.0,
    "max_per": 80.0,
    "block_negative_roe_below": -10.0,
    "max_pbr": 10.0,
    "min_roe": 0.0,
    "pos_250d_high_max_pct": 98.0,
    "pos_250d_low_min_pct": 5.0,
    "credit_guard_enabled": True,
    "max_credit_ratio_pct": 7.0,
    "hard_credit_ratio_pct": 10.0,
}


class ParseExtractTest(unittest.TestCase):
    def test_parse_float_signed_comma(self) -> None:
        self.assertEqual(_parse_float("+12.40"), 12.4)
        self.assertEqual(_parse_float("-1,234.5"), -1234.5)
        self.assertEqual(_parse_float(" 0.08 "), 0.08)
        self.assertIsNone(_parse_float(""))
        self.assertIsNone(_parse_float("N/A"))
        self.assertIsNone(_parse_float("--"))

    def test_extract_ka10001(self) -> None:
        body = {
            "per": "12.40",
            "pbr": "1.15",
            "roe": "+11.20",
            "eps": "1,000",
            "bps": "8500",
            "mac": "15200",
            "250hgst": "+100000",
            "250lwst": "-50000",
            "crd_rt": "+0.08",
        }
        out = _extract_ka10001_fundamentals(body)
        self.assertEqual(out["per"], 12.4)
        self.assertEqual(out["pbr"], 1.15)
        self.assertEqual(out["roe"], 11.2)
        self.assertEqual(out["mac"], 15200.0)
        self.assertEqual(out["high_250"], 100000.0)
        self.assertEqual(out["low_250"], 50000.0)
        self.assertEqual(out["crd_rt"], 0.08)

    def test_extract_empty_safe(self) -> None:
        out = _extract_ka10001_fundamentals({"per": "", "pbr": "N/A", "roe": None})
        self.assertIsNone(out["per"])
        self.assertIsNone(out["pbr"])
        self.assertIsNone(out["roe"])


class FundamentalsHardSoftTest(unittest.TestCase):
    def test_negative_pbr_hard(self) -> None:
        chk = check_fundamentals({"pbr": -0.5, "per": 5.0, "roe": 5.0, "mac": 500.0}, 10000, cfg=_CFG)
        self.assertFalse(chk.ok)
        self.assertTrue(chk.severe)
        self.assertIn("자본잠식", chk.detail)

    def test_severe_negative_roe_is_soft(self) -> None:
        """바이오 등 적자 ROE는 hard SKIP 하지 않고 soft → 자동 ½배정."""
        chk = check_fundamentals(
            {"roe": -31.5, "per": -2.0, "pbr": 1.0, "mac": 500.0}, 10000, cfg=_CFG
        )
        self.assertFalse(chk.ok)
        self.assertFalse(chk.severe)
        self.assertIn("심각한 적자", chk.detail)
        result = GuardResult("347850", "디앤디파마텍", 38700, SOURCE_AUTO, checks=[chk])
        soften_auto_guard(result, {"auto_soften": True})
        self.assertEqual(result.verdict, "pass")
        self.assertTrue(chk.soft)

    def test_ultra_micro_cap(self) -> None:
        chk = check_fundamentals(
            {"mac": 20.0, "per": 10.0, "pbr": 1.0, "roe": 5.0}, 10000, cfg=_CFG
        )
        self.assertFalse(chk.ok)
        self.assertTrue(chk.severe)
        self.assertIn("초소형주", chk.detail)

    def test_high_per_soft_then_soften(self) -> None:
        chk = check_fundamentals(
            {"per": 120.0, "pbr": 2.0, "roe": 8.0, "mac": 500.0}, 10000, cfg=_CFG
        )
        self.assertFalse(chk.ok)
        self.assertFalse(chk.severe)
        result = GuardResult("005930", "삼성전자", 10000, SOURCE_AUTO, checks=[chk])
        soften_auto_guard(result, {"auto_soften": True})
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)

    def test_mild_negative_roe_soft(self) -> None:
        chk = check_fundamentals(
            {"roe": -5.0, "per": 12.0, "pbr": 1.0, "mac": 500.0}, 10000, cfg=_CFG
        )
        self.assertFalse(chk.ok)
        self.assertFalse(chk.severe)
        self.assertIn("ROE", chk.detail)

    def test_250d_bottom_soft(self) -> None:
        # low=10000 high=20000 price=10100 → pos ≈ 1%
        chk = check_fundamentals(
            {
                "per": 10.0,
                "pbr": 1.0,
                "roe": 10.0,
                "mac": 500.0,
                "high_250": 20000.0,
                "low_250": 10000.0,
            },
            10100,
            cfg=_CFG,
        )
        self.assertFalse(chk.ok)
        self.assertFalse(chk.severe)
        self.assertIn("바닥권", chk.detail)

    def test_250d_top_soft(self) -> None:
        chk = check_fundamentals(
            {
                "per": 10.0,
                "pbr": 1.0,
                "roe": 10.0,
                "mac": 500.0,
                "high_250": 20000.0,
                "low_250": 10000.0,
            },
            19900,
            cfg=_CFG,
        )
        self.assertFalse(chk.ok)
        self.assertIn("고점권", chk.detail)

    def test_pass_summary(self) -> None:
        chk = check_fundamentals(
            {
                "per": 12.4,
                "pbr": 1.15,
                "roe": 11.2,
                "mac": 15200.0,
                "high_250": 20000.0,
                "low_250": 10000.0,
            },
            16200,
            cfg=_CFG,
        )
        self.assertTrue(chk.ok)
        self.assertIn("PER 12.4", chk.detail)
        self.assertIn("시총 15,200억", chk.detail)


class CreditRatioTest(unittest.TestCase):
    def test_soft_warn(self) -> None:
        chk = check_credit_ratio({"credit_ratio": 7.8}, cfg=_CFG)
        self.assertFalse(chk.ok)
        self.assertFalse(chk.severe)
        self.assertIn("신용주의", chk.detail)

    def test_hard_block(self) -> None:
        chk = check_credit_ratio({"credit_ratio": 10.0}, cfg=_CFG)
        self.assertFalse(chk.ok)
        self.assertTrue(chk.severe)
        self.assertIn("신용과열", chk.detail)

    def test_ok(self) -> None:
        chk = check_credit_ratio({"credit_ratio": 3.2}, cfg=_CFG)
        self.assertTrue(chk.ok)


class FailOpenSnapshotTest(unittest.TestCase):
    def test_missing_fundamentals_and_credit_pass(self) -> None:
        fund = check_fundamentals(None, 10000, cfg=_CFG)
        cred = check_credit_ratio(None, cfg=_CFG)
        self.assertIsNone(fund.ok)
        self.assertFalse(fund.hard)
        self.assertIn("미제공", fund.detail)
        self.assertIsNone(cred.ok)
        self.assertFalse(cred.hard)
        result = GuardResult(
            "069500", "KODEX", 10000, SOURCE_AUTO, checks=[fund, cred]
        )
        self.assertEqual(result.verdict, "pass")
        self.assertEqual(result.failed, [])
        self.assertEqual(result.errors, [])


class CreditCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        clear_fundamental_caches()

    def tearDown(self) -> None:
        clear_fundamental_caches()

    def test_ttl_avoids_redundant_call(self) -> None:
        body = {
            "crd_trde_trend": [
                {"dt": "20241211", "remn_rt": "5.50", "shr_rt": ""},
            ]
        }
        with mock.patch("api.ka10013.fn_ka10013", return_value=body) as m:
            a = fetch_credit_cached("host", "005930", cfg=_CFG)
            b = fetch_credit_cached("host", "005930", cfg=_CFG)
        self.assertEqual(a["credit_ratio"], 5.5)
        self.assertEqual(b["credit_ratio"], 5.5)
        self.assertEqual(m.call_count, 1)


if __name__ == "__main__":
    unittest.main()
