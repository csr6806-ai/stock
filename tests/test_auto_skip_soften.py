"""auto buy SKIP 완화 — 심각할 때만 미주문.  python -m unittest tests.test_auto_skip_soften"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading.entry_guard import (
    SOURCE_AUTO,
    GuardCheck,
    GuardResult,
    check_plan,
    soften_auto_guard,
)
from utils import sell_cooldown as sc


CFG = {
    "min_rr": 2.0,
    "rr_strict": True,
    "rr_cost_buffer_pct": 0.3,
    "rr_max_atr_mult": 4.0,
    "plan_max_premium_pct": 2.0,
    "near_miss_soften": True,
    "rr_near_miss": 0.2,
    "auto_soften": True,
    "rr_hard_min": 0.8,
}


class SellCooldownJsonTest(unittest.TestCase):
    def test_last_loss_sell_day_reads_without_nameerror(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "loss_sell_dates.json"
            path.write_text('{"005930": "20261201"}\n', encoding="utf-8")
            with mock.patch.object(sc, "_LOSS_FILE", path):
                self.assertEqual(sc.last_loss_sell_day("005930"), "20261201")
                self.assertIsNone(sc.last_loss_sell_day("000660"))


class AutoPlanSoftenTest(unittest.TestCase):
    def test_auto_rr_above_hard_min_is_half(self) -> None:
        # 현재가 10940, 손절 9330, 목표 12900 → 실현 가능하면 실질RR ~1.17
        plan = {"entry": 10940, "stop": 9330, "target": 12900}
        chk = check_plan(plan, 10940, CFG, atr_pct=8.0, auto=True, code="053300", name="한국정보인증")
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertIn("자동완화", chk.detail)

    def test_auto_rr_collapse_below_entry_rebuilds_soft(self) -> None:
        """디앤디파마텍류: 진입가 이하 + 직전저항 목표로 RR 붕괴 → ATR 목표가 재산출 ½ soft."""
        plan = {"entry": 39050, "stop": 35250, "target": 39550}
        chk = check_plan(
            plan, 38700, CFG, atr_pct=3.0, auto=True, code="347850", name="디앤디파마텍"
        )
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertIn("재산출", chk.detail)
        self.assertIn("한도 내", chk.detail)
        self.assertIn("진입가", chk.detail)
        self.assertNotIn("계획진입", chk.detail)

    def test_auto_rr_collapse_atr_missing_rebuilds_soft(self) -> None:
        """ATR 미산출 + 실질RR 0.5: 비용보정 하한 RR 목표가 재산출 → ½ soft."""
        cfg = {**CFG, "rr_atr_soft_slack_pct": 3.0, "rr_atr_hard_slack_pct": 10.0}
        plan = {"entry": 39750, "stop": 35950, "target": 41750}
        chk = check_plan(
            plan, 39710, cfg, atr_pct=None, auto=True, code="347850", name="디앤디파마텍"
        )
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertIn("재산출", chk.detail)
        self.assertGreaterEqual(chk.rr_report.net_rr, 0.8 - 1e-9)

    def test_auto_rr_collapse_low_atr_rebuilds_before_feasible_block(self) -> None:
        """저ATR로 원목표가 실현성 FAIL 이어도 진입가 이하이면 재산출 우선."""
        cfg = {**CFG, "rr_atr_soft_slack_pct": 3.0, "rr_atr_hard_slack_pct": 10.0}
        plan = {"entry": 39750, "stop": 35950, "target": 41750}
        chk = check_plan(
            plan, 39710, cfg, atr_pct=1.0, auto=True, code="347850", name="디앤디파마텍"
        )
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertIn("재산출", chk.detail)

    def test_auto_rr_collapse_while_chasing_releases(self) -> None:
        """진입가 웃돈 RR 붕괴도 자동에선 SKIP 없이 계획차단해제(½)."""
        plan = {"entry": 4625, "stop": 4335, "target": 4650}
        chk = check_plan(plan, 4640, CFG, atr_pct=6.0, auto=True, code="059210", name="메타")
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertIn("계획차단해제", chk.detail)

    def test_auto_plan_premium_low_rr_releases(self) -> None:
        """진입가 +0.3% 한도 내·실질RR 0.39 → 자동 계획필터 SKIP 삭제·½ soft."""
        plan = {"entry": 39950, "stop": 36150, "target": 41750}
        # 39950 * 1.003 ≈ 40070
        chk = check_plan(
            plan, 40070, CFG, atr_pct=3.0, auto=True, code="347850", name="디앤디파마텍"
        )
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertIn("계획차단해제", chk.detail)
        self.assertFalse(chk.severe)

    def test_auto_target_above_upper_releases(self) -> None:
        plan = {"entry": 10940, "stop": 9330, "target": 12900}
        chk = check_plan(plan, 10940, CFG, atr_pct=8.0, upper=10940, auto=True)
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertIn("계획차단해제", chk.detail)

    def test_auto_atr_near_miss_soft(self) -> None:
        cfg = {**CFG, "rr_atr_soft_slack_pct": 3.0, "rr_atr_hard_slack_pct": 10.0}
        plan = {"entry": 362000, "stop": 345500, "target": 433000}
        chk = check_plan(plan, 361000, cfg, atr_pct=4.5, auto=True, code="373220", name="LG엔솔")
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertEqual(getattr(chk, "tag", ""), "NEAR_MISS_ATR")

    def test_manual_strict_still_blocks_near_miss(self) -> None:
        plan = {"entry": 50000, "stop": 47500, "target": 54500}
        chk = check_plan(plan, 50000, CFG, atr_pct=5.0, auto=False)
        self.assertFalse(chk.ok)


class SoftenGuardTest(unittest.TestCase):
    def test_volume_fail_becomes_soft_pass(self) -> None:
        gr = GuardResult("A", "가", 1000, SOURCE_AUTO)
        gr.checks = [
            GuardCheck("volume", "거래량", False, "최근 5분 0.33배"),
            GuardCheck("rsi", "RSI", False, "RSI14 71.2 (허용 40~65)"),
            GuardCheck("upper", "상한가", True, "여유"),
        ]
        soften_auto_guard(gr, {"auto_soften": True})
        self.assertEqual(gr.verdict, "pass")
        self.assertEqual(len(gr.soft_passes), 2)
        self.assertFalse(gr.failed)

    def test_upper_limit_still_blocks(self) -> None:
        gr = GuardResult("A", "가", 10940, SOURCE_AUTO)
        gr.checks = [
            GuardCheck("volume", "거래량", False, "0.00배"),
            GuardCheck("upper", "상한가", False, "현재가 10,940 / 상한가 10,940", severe=True),
        ]
        soften_auto_guard(gr, {"auto_soften": True})
        self.assertEqual(gr.verdict, "block")
        self.assertTrue(any(c.key == "upper" and c.ok is False for c in gr.checks))

    def test_micro_fetch_error_fail_open(self) -> None:
        gr = GuardResult("A", "가", 1000, SOURCE_AUTO)
        gr.checks = [GuardCheck("volume", "거래량", None, "분봉 조회 실패", hard=True)]
        soften_auto_guard(gr, {"auto_soften": True})
        self.assertEqual(gr.verdict, "pass")
        self.assertFalse(gr.errors)


class SettingsSoftenTest(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_auto_buy_settings, get_entry_guard

        eg = get_entry_guard()
        self.assertTrue(eg["auto_soften"])
        self.assertAlmostEqual(float(eg["rr_hard_min"]), 0.8, places=2)
        buy = get_auto_buy_settings()
        self.assertTrue(buy["crowd_soften"])
        self.assertTrue(buy["basket_skip_to_half"])
        self.assertTrue(buy["gemini_reject_soften"])
        self.assertGreaterEqual(int(buy["crowd_keep_n"]), 3)

    def test_liquidity_never_fails_guard(self) -> None:
        from datetime import datetime

        import pandas as pd

        today = datetime.now().strftime("%Y%m%d")
        rows = [{"date": f"202601{i:02d}", "trade_value": 800} for i in range(1, 21)]
        rows.append({"date": today, "trade_value": 100})
        daily = pd.DataFrame(rows)
        cfg = {
            "min_avg_value_kospi_mil": 1500,
            "min_avg_value_kosdaq_mil": 500,
            "min_value_pace": 0.5,
        }
        from trading.entry_guard import check_liquidity

        chk = check_liquidity(daily, "0", datetime(2026, 3, 2, 14, 0), cfg)
        self.assertTrue(chk.ok)
        gr = GuardResult("058850", "KTcs", 2330, SOURCE_AUTO)
        gr.checks = [chk]
        self.assertEqual(gr.verdict, "pass")


if __name__ == "__main__":
    unittest.main()
