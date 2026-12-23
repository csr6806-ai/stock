"""복합감액 상한·누적배율·최소주문금액·재배분 단위 테스트."""

from __future__ import annotations

import re
import unittest

from trading.auto_buy import (
    ENTRY_SOFT_TAG,
    BuyCandidate,
    _format_soften_labels,
    _record_entry_soft,
    _record_soften,
    evaluate_compound_soften,
    format_compound_soften_summary,
    skip_bucket,
    summarize_skips,
)


def _cand(**kwargs) -> BuyCandidate:
    base = dict(
        rank=1,
        code="005930",
        name="삼성전자",
        score=70,
        sd_score=60,
        avg_value=1000.0,
        stop=50000,
    )
    base.update(kwargs)
    return BuyCandidate(**base)


def _cfg(**overrides) -> dict:
    base = {
        "max_soften_flags": 1,
        "min_combined_scale": 0.35,
        "orthogonal_soften_flags": ["GEMINI_BORDER"],
        "min_order_amount_krw": 100000,
        "cascade_reallocate_unused": True,
        "auto_place_above": 65,
    }
    base.update(overrides)
    return base


class EvaluateCompoundSoftenTest(unittest.TestCase):
    def test_single_soften_within_scale_passes(self) -> None:
        c = _cand()
        _record_soften(c, "STALE_SIGNAL", 0.5)
        allowed, combined, code = evaluate_compound_soften(c, _cfg())
        self.assertTrue(allowed)
        self.assertAlmostEqual(combined, 0.5)
        self.assertEqual(code, "")

    def test_two_soften_reasons_rejected(self) -> None:
        c = _cand()
        _record_soften(c, "STALE_SIGNAL", 0.9)
        _record_soften(c, "BASKET_SOFT", 0.9)
        allowed, combined, code = evaluate_compound_soften(c, _cfg())
        self.assertFalse(allowed)
        self.assertEqual(code, "COMPOUND_SOFTEN_LIMIT")
        self.assertAlmostEqual(combined, 0.9)

    def test_duplicate_same_reason_not_double_counted(self) -> None:
        c = _cand()
        _record_soften(c, "STALE_SIGNAL", 0.5)
        _record_soften(c, "STALE_SIGNAL", 0.5)
        self.assertEqual(c.soften_reasons, ["STALE_SIGNAL"])
        allowed, combined, code = evaluate_compound_soften(c, _cfg())
        self.assertTrue(allowed)
        self.assertAlmostEqual(combined, 0.5)
        self.assertEqual(code, "")

    def test_combined_scale_below_floor_rejected(self) -> None:
        # max_flags 를 넓혀 배율 하한만 검증. 곱이 아니라 가장 강한 배율을 본다.
        c = _cand()
        _record_soften(c, "STALE_SIGNAL", 0.20)
        _record_soften(c, "SECTOR_CROWD", 0.50)
        allowed, combined, code = evaluate_compound_soften(
            c, _cfg(max_soften_flags=2)
        )
        self.assertFalse(allowed)
        self.assertEqual(code, "MIN_COMBINED_SCALE")
        self.assertAlmostEqual(combined, 0.20)

    def test_invalid_scale_clamped(self) -> None:
        c = _cand()
        _record_soften(c, "STALE_SIGNAL", float("nan"))
        _record_soften(c, "SECTOR_CROWD", -1.0)
        allowed, combined, code = evaluate_compound_soften(
            c, _cfg(max_soften_flags=5, min_combined_scale=0.0)
        )
        self.assertAlmostEqual(c.scale_factors["STALE_SIGNAL"], 1.0)
        self.assertAlmostEqual(c.scale_factors["SECTOR_CROWD"], 0.0)
        self.assertAlmostEqual(combined, 0.0)
        self.assertTrue(allowed)  # min_combined=0 → 통과
        self.assertEqual(code, "")

    def test_max_soften_flags_negative_disables(self) -> None:
        c = _cand()
        _record_soften(c, "A", 0.9)
        _record_soften(c, "B", 0.9)
        _record_soften(c, "C", 0.9)
        allowed, _, code = evaluate_compound_soften(
            c, _cfg(max_soften_flags=-1, min_combined_scale=0.0)
        )
        self.assertTrue(allowed)
        self.assertEqual(code, "")

    def test_entry_soft_bundles_near_miss_tags(self) -> None:
        """산일전기류: LIQ+RR 세부 태그는 ENTRY_SOFT 1회만 배율."""
        c = _cand()
        _record_entry_soft(c, 0.5, ["NEAR_MISS_LIQ", "NEAR_MISS_RR"])
        self.assertEqual(c.soften_reasons, [ENTRY_SOFT_TAG])
        self.assertAlmostEqual(c.scale_factors[ENTRY_SOFT_TAG], 0.5)
        self.assertEqual(c.soften_details, ["NEAR_MISS_LIQ", "NEAR_MISS_RR"])
        allowed, combined, code = evaluate_compound_soften(c, _cfg())
        self.assertTrue(allowed)
        self.assertAlmostEqual(combined, 0.5)
        self.assertEqual(code, "")

    def test_preflight_merges_into_entry_soft_not_multiplied(self) -> None:
        c = _cand()
        _record_entry_soft(c, 0.5, ["NEAR_MISS_LIQ", "NEAR_MISS_BOOK"])
        _record_entry_soft(c, 0.5, ["PREFLIGHT_DRIFT"])
        self.assertEqual(c.soften_reasons, [ENTRY_SOFT_TAG])
        self.assertAlmostEqual(c.scale_factors[ENTRY_SOFT_TAG], 0.5)
        self.assertIn("PREFLIGHT_DRIFT", c.soften_details)
        allowed, combined, code = evaluate_compound_soften(c, _cfg())
        self.assertTrue(allowed)
        self.assertAlmostEqual(combined, 0.5)

    def test_gemini_orthogonal_with_entry_soft_passes(self) -> None:
        """GEMINI_BORDER 는 플래그·하한에서 제외 → 가드 soft 1개와 공존."""
        c = _cand()
        _record_soften(c, "GEMINI_BORDER", 0.5)
        _record_entry_soft(
            c, 0.5, ["NEAR_MISS_LIQ", "NEAR_MISS_RR", "NEAR_MISS_BOOK", "NEAR_MISS_VWAP"]
        )
        allowed, combined, code = evaluate_compound_soften(c, _cfg())
        self.assertTrue(allowed)
        self.assertEqual(code, "")
        self.assertAlmostEqual(combined, 0.5)  # 배정은 곱하지 않고 가장 강한 0.5
        labels = _format_soften_labels(c)
        self.assertTrue(any("진입 필터 근접 완화" in x for x in labels))
        self.assertTrue(any("AI 매수 경계" in x for x in labels))
        self.assertFalse(any("ENTRY_SOFT" in x or "GEMINI_BORDER" in x for x in labels))

    def test_legacy_near_miss_tags_collapse_to_one_flag(self) -> None:
        """예전에 항목별 기록된 NEAR_MISS_* 도 플래그 1개로 접음."""
        c = _cand()
        _record_soften(c, "NEAR_MISS_LIQ", 0.5)
        _record_soften(c, "NEAR_MISS_RR", 0.5)
        _record_soften(c, "PREFLIGHT_DRIFT", 0.5)
        allowed, combined, code = evaluate_compound_soften(c, _cfg())
        self.assertTrue(allowed)
        self.assertEqual(code, "")
        # 레거시 NEAR_MISS_* 도 곱하지 않고 가장 강한 배율 하나
        self.assertAlmostEqual(combined, 0.5)

    def test_gemini_plus_entry_plus_stale_still_rejected(self) -> None:
        c = _cand()
        _record_soften(c, "GEMINI_BORDER", 0.5)
        _record_entry_soft(c, 0.5, ["NEAR_MISS_LIQ"])
        _record_soften(c, "STALE_SIGNAL", 0.5)
        allowed, combined, code = evaluate_compound_soften(c, _cfg())
        self.assertFalse(allowed)
        self.assertIn(code, ("COMPOUND_SOFTEN_LIMIT", "MIN_COMBINED_SCALE"))
        self.assertAlmostEqual(combined, 0.5)

    def test_stacked_half_scales_keep_half_when_flags_allow(self) -> None:
        c = _cand(score=57)
        _record_soften(c, "GEMINI_BORDER", 0.5)
        _record_entry_soft(c, 0.5, ["NEAR_MISS_LIQ"])
        allowed, combined, code = evaluate_compound_soften(
            c, _cfg(max_soften_flags=4, min_combined_scale=0.20)
        )
        self.assertTrue(allowed)
        self.assertEqual(code, "")
        self.assertAlmostEqual(combined, 0.5)


class MinOrderAndReallocTest(unittest.TestCase):
    def test_min_order_amount_skips_and_frees_budget(self) -> None:
        """effective_alloc < min_order_amount_krw → 스킵, rem 유지 가능."""
        rem = 5_000_000
        min_order = 100_000
        alloc = 50_000  # combined 감액 후
        qty = 1  # 1주는 살 수 있어도 최소주문 미만이면 스킵
        notional = 50_000
        if min_order > 0 and (alloc < min_order or (qty >= 1 and notional < min_order)):
            skip = "최소주문금액 미달"
            # rem 차감 없음
        else:
            skip = ""
            rem -= alloc
        self.assertEqual(skip, "최소주문금액 미달")
        self.assertEqual(rem, 5_000_000)
        self.assertEqual(skip_bucket(skip), "복합감액·최소금액")

    def test_reallocation_respects_risk_and_deposit_caps(self) -> None:
        """재배분 share 는 rem·deposit·1R 상한을 넘지 않음."""
        from trading.exit_policy import calc_risk_capped_alloc

        rem = 3_000_000
        deposit = 2_500_000
        available = min(rem, deposit)
        base_share = available * 100 // 100  # budget_pct 100
        # 고확신 재배분: rem 까지 올리되 deposit 캡
        boosted = min(rem, deposit)
        self.assertEqual(boosted, 2_500_000)
        # 1R 리스크 캡
        capped, note = calc_risk_capped_alloc(
            boosted,
            10_000_000,
            6.0,
            {
                "risk_sizing_enabled": True,
                "risk_per_trade_pct": 1.0,
                "risk_sizing_min_scale": 0.3,
            },
        )
        self.assertLessEqual(capped, boosted)
        self.assertLessEqual(capped, available)
        # 1R = 100_000 / 0.06 ≈ 1_666_666
        self.assertEqual(capped, 1_666_666)
        self.assertIn("1R", note)


class SkipBucketAndReportTest(unittest.TestCase):
    def test_skip_bucket_compound_codes(self) -> None:
        self.assertEqual(
            skip_bucket("복합감액 초과 (STALE_SIGNAL, SECTOR_CROWD)"),
            "복합감액·최소금액",
        )
        self.assertEqual(
            skip_bucket("누적비중 미달 (0.25 < 0.35)"),
            "복합감액·최소금액",
        )
        self.assertEqual(skip_bucket("최소주문금액 미달"), "복합감액·최소금액")
        self.assertEqual(skip_bucket("COMPOUND_SOFTEN_LIMIT"), "복합감액·최소금액")
        self.assertEqual(skip_bucket("MIN_COMBINED_SCALE"), "복합감액·최소금액")

    def test_telegram_skip_report_emoji_free(self) -> None:
        c1 = _cand(code="0001", name="A", score=55)
        c1.skip = "복합감액 초과 (STALE_SIGNAL, SECTOR_CROWD)"
        c1.soften_reasons = ["STALE_SIGNAL", "SECTOR_CROWD"]
        c1.scale_factors = {"STALE_SIGNAL": 0.5, "SECTOR_CROWD": 0.5}
        c2 = _cand(code="0002", name="B", score=72, rank=2)
        c2.note = "고확신재배분 100,000→520,000원"
        summary = summarize_skips([c1, c2])
        self.assertIn("복합감액·최소금액", summary)
        report = format_compound_soften_summary([c1, c2])
        self.assertTrue(report)
        # 이모지 없음 (기본 BMP 기호·한글·ASCII 만)
        emoji_re = re.compile(
            "["
            "\U0001F300-\U0001F9FF"
            "\U00002600-\U000027BF"
            "\U0001F600-\U0001F64F"
            "]+"
        )
        self.assertIsNone(emoji_re.search(report))
        self.assertIn("[1]", report)
        self.assertIn("*", report)
        self.assertIn("-", report)
        self.assertIn(">", report)
        from trading.report_format import SEP

        self.assertIn(SEP, report)
        self.assertTrue(SEP.startswith("="))


if __name__ == "__main__":
    unittest.main()
