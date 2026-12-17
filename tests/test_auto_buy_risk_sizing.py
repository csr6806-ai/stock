"""1R 리스크 균등 포지션 사이징 단위 테스트."""

from __future__ import annotations

import unittest
from unittest import mock

from trading.auto_buy import BuyCandidate, format_risk_sizing_report
from trading.exit_policy import calc_risk_capped_alloc, resolve_entry_stop_pct


def _cfg(**overrides) -> dict:
    base = {
        "risk_sizing_enabled": True,
        "risk_per_trade_pct": 1.0,
        "risk_sizing_min_scale": 0.3,
        "risk_sizing_stop_max_pct": 6.0,
    }
    base.update(overrides)
    return base


class CalcRiskCappedAllocTest(unittest.TestCase):
    def test_low_vol_no_shrink(self) -> None:
        # budget 1천만 · 1R=10만 · stop -2% → cap=500만 ≥ base 300만
        capped, note = calc_risk_capped_alloc(3_000_000, 10_000_000, 2.0, _cfg())
        self.assertEqual(capped, 3_000_000)
        self.assertEqual(note, "")

    def test_high_vol_1r_cap(self) -> None:
        # stop -6% → cap = 100_000 / 0.06 = 1_666_666
        capped, note = calc_risk_capped_alloc(3_000_000, 10_000_000, 6.0, _cfg())
        self.assertEqual(capped, 1_666_666)
        self.assertIn("1R리스크캡", note)
        self.assertIn("3,000,000", note)
        self.assertIn("1,666,666", note)

    def test_min_scale_floor(self) -> None:
        # stop -20% · stop_max도 20% → 클램프 없음 · raw cap=500_000, min_scale 0.3 → 900_000
        capped, note = calc_risk_capped_alloc(
            3_000_000, 10_000_000, 20.0, _cfg(risk_sizing_stop_max_pct=20.0)
        )
        self.assertEqual(capped, 900_000)
        self.assertIn("1R리스크캡", note)

    def test_deep_stop_clamped_to_stop_max(self) -> None:
        # 계획 손절 39% → 사이징 6% · 1R≈949,867 → cap = int(949867.4/0.06)=15,831,123
        # (클램프 없으면 ≈2.43M — 최대예수금 소액 집행의 원인)
        capped, note = calc_risk_capped_alloc(
            19_992_407, 94_986_740, 39.0, _cfg(risk_sizing_stop_max_pct=6.0)
        )
        self.assertEqual(capped, 15_831_123)
        self.assertIn("1R리스크캡", note)
        self.assertIn("39.0%", note)
        self.assertIn("사이징 6.0%", note)

    def test_disabled_passthrough(self) -> None:
        capped, note = calc_risk_capped_alloc(3_000_000, 10_000_000, 6.0, _cfg(risk_sizing_enabled=False))
        self.assertEqual(capped, 3_000_000)
        self.assertEqual(note, "")

    def test_budget_zero_passthrough(self) -> None:
        capped, note = calc_risk_capped_alloc(3_000_000, 0, 6.0, _cfg())
        self.assertEqual(capped, 3_000_000)
        self.assertEqual(note, "")

    def test_stop_pct_zero_uses_stop_min(self) -> None:
        # stop_min 3% → cap = 100_000 / 0.03 ≈ 3_333_333 ≥ base → 무축소
        with mock.patch("trading.exit_policy.get_exit_policy", return_value={"stop_min_pct": 3.0}):
            capped, note = calc_risk_capped_alloc(3_000_000, 10_000_000, 0.0, _cfg())
        self.assertEqual(capped, 3_000_000)
        self.assertEqual(note, "")

    def test_stop_pct_zero_high_base_still_caps(self) -> None:
        # stop_min 3% · base 5M → cap ≈ 3.33M
        with mock.patch("trading.exit_policy.get_exit_policy", return_value={"stop_min_pct": 3.0}):
            capped, note = calc_risk_capped_alloc(5_000_000, 10_000_000, -0.0, _cfg())
        self.assertEqual(capped, 3_333_333)
        self.assertIn("1R리스크캡", note)

    def test_missing_settings_keys_fallback(self) -> None:
        # get_auto_buy_settings 가 신규 키 없이 와도 기본값으로 동작
        stub = {
            "min_score": 50,
            # risk_* 키 의도적 누락
        }
        with mock.patch("utils.settings.get_auto_buy_settings", return_value=stub):
            capped, note = calc_risk_capped_alloc(3_000_000, 10_000_000, 6.0, {})
        self.assertEqual(capped, 1_666_666)
        self.assertIn("1R리스크캡", note)


class ResolveEntryStopPctTest(unittest.TestCase):
    def test_measured_stop(self) -> None:
        pct = resolve_entry_stop_pct(price=10_000, stop=9_400)
        self.assertAlmostEqual(pct, 6.0, places=4)

    def test_atr_fallback(self) -> None:
        with mock.patch("trading.exit_policy.stop_pct", return_value=4.5) as sp:
            pct = resolve_entry_stop_pct(price=10_000, stop=0, atr_pct_val=3.0)
        self.assertEqual(pct, 4.5)
        sp.assert_called_once()

    def test_none(self) -> None:
        self.assertEqual(resolve_entry_stop_pct(price=0, stop=0), 0.0)


class FormatRiskSizingReportTest(unittest.TestCase):
    def test_report_shape(self) -> None:
        c = BuyCandidate(
            rank=1,
            code="005930",
            name="삼성전자",
            score=70,
            sd_score=60,
            avg_value=100.0,
            stop=9400,
            risk_stop_pct=6.0,
            risk_alloc_before=3_000_000,
            risk_alloc_after=1_666_666,
        )
        text = format_risk_sizing_report([c], 10_000_000, _cfg())
        self.assertIn("[1] 1R 리스크 균등 포지션 사이징 결과", text)
        self.assertIn("예산 대비 1.0%", text)
        self.assertIn("리스크 캡핑 적용: 1종목", text)
        self.assertIn("삼성전자(005930)", text)
        self.assertIn("손절폭 -6.0%", text)
        self.assertIn("3,000,000원에서 1,666,666원으로 축소", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


if __name__ == "__main__":
    unittest.main()
