"""recmtotal LIVE 백필 스캔 · 마감가드 체결강도/VWAP.
python -m unittest tests.test_recmtotal_backfill_close_guard
"""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.recm_total import TotalResult
from trading.recm_total_rules import (
    apply_entry_zone_gate,
    apply_live_entry_check,
    apply_tape_confirm,
    format_backfill_close_guard_summary,
)


def _item(
    code: str,
    *,
    total: int = 70,
    plan: dict | None = None,
    metrics: dict | None = None,
    liquidity=None,
    log_action: str = "buy_ok",
) -> SimpleNamespace:
    ch = SimpleNamespace(
        code=code,
        name=code,
        plan=plan or {"entry": 10000, "stop": 9500, "target": 11000, "rr": 2.0},
        metrics=metrics or {"close": 10000, "gap_ma20": 0.5},
        liquidity=liquidity,
    )
    return SimpleNamespace(
        chart=ch,
        data=SimpleNamespace(investor=[]),
        sd=SimpleNamespace(total=60),
        total=total,
        log_action=log_action,
        log_note="",
    )


def _live_cfg(**extra) -> dict:
    base = {
        "live_entry_check": True,
        "live_check_top_n": 5,
        "live_check_max_scan": 12,
        "chase_gap_pct": 4.0,
    }
    base.update(extra)
    return base


class LiveBackfillTest(unittest.TestCase):
    def test_live_entry_backfill_scans_past_top5(self) -> None:
        """1–2위 프리미엄 차단 → 6–7위까지 백필해 통과 5개 확보."""
        items = [_item(f"R{i}", total=80 - i) for i in range(1, 9)]
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = items

        def _quote(_host, code):
            # R1,R2: 고프리미엄 → 차단 / 나머지 정상
            if code in ("R1", "R2"):
                return {"cur_prc": "10500", "flu_rt": "1.0"}
            return {"cur_prc": "10050", "flu_rt": "0.5"}

        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value=_live_cfg(),
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0, "max_change_pct": 8.0, "gap_pct": 4.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "api.ka10001.fn_ka10001", side_effect=_quote
        ):
            apply_live_entry_check(result, host="h")

        self.assertEqual(items[0].log_action, "buy_block")
        self.assertEqual(items[1].log_action, "buy_block")
        self.assertGreaterEqual(result.live_scanned, 7)
        self.assertEqual(result.live_passed, 5)
        # R8 은 목표 통과 후 미검증 → LIVE_SCAN_CAP
        self.assertIn("LIVE_SCAN_CAP", result.rule_notes.get("R8", ""))

    def test_live_entry_stops_at_max_scan(self) -> None:
        items = [_item(f"S{i}", total=80 - i) for i in range(1, 16)]
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = items

        def _quote(_host, code):
            # 전부 프리미엄 차단 → 통과 0, 스캔만 상한까지
            return {"cur_prc": "10500", "flu_rt": "1.0"}

        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value=_live_cfg(live_check_max_scan=12),
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0, "max_change_pct": 8.0, "gap_pct": 4.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "api.ka10001.fn_ka10001", side_effect=_quote
        ):
            apply_live_entry_check(result, host="h")

        self.assertEqual(result.live_scanned, 12)
        self.assertEqual(result.live_passed, 0)
        self.assertIn("LIVE_SCAN_CAP", result.rule_notes.get("S13", ""))
        self.assertIn("LIVE_SCAN_CAP", result.rule_notes.get("S15", ""))


class CloseGuardTest(unittest.TestCase):
    def test_close_guard_tightens_tape_strength_to_105(self) -> None:
        liq = SimpleNamespace(pace=1.2, strength=98.0, spread_ticks=1)
        item = _item("A", liquidity=liq)
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        cfg = {
            "tape_confirm": True,
            "tape_min_strength": 95,
            "tape_close_min_strength": 105.0,
            "tape_fail_closed_intraday": True,
        }
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=cfg
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"min_value_pace": 0.5, "max_spread_ticks": 3},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "trading.recm_total_rules.session_act_phase", return_value="active"
        ):
            apply_tape_confirm(result, market_open=True)
        self.assertEqual(item.log_action, "buy_ok")

        item2 = _item("B", liquidity=SimpleNamespace(pace=1.2, strength=98.0, spread_ticks=1))
        result2 = TotalResult("0", "c", 1, "pullback", {})
        result2.ranked = [item2]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=cfg
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"min_value_pace": 0.5, "max_spread_ticks": 3},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "trading.recm_total_rules.session_act_phase", return_value="close_guard"
        ):
            apply_tape_confirm(result2, market_open=True)
        self.assertEqual(item2.log_action, "observe")
        self.assertIn("TAPE_WAIT", result2.rule_notes["B"])
        self.assertIn("105", result2.rule_notes["B"])

    def test_close_guard_blocks_vwap_chase_above_1_5_pct(self) -> None:
        item = _item(
            "A",
            metrics={"close": 10210, "vwap": 10000},
            plan={"entry": 10000, "stop": 9500, "target": 11000},
        )
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.live_quotes = {"A": 10210}  # +2.1% vs VWAP 10000
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={
                "entry_zone_gate": True,
                "entry_zone_below_pct": 3.0,
                "entry_zone_require_live_intraday": True,
                "close_max_vwap_premium_pct": 1.5,
            },
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "trading.recm_total_rules.session_act_phase", return_value="close_guard"
        ):
            apply_entry_zone_gate(result, market_open=True)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("CLOSE_VWAP_CHASE", result.rule_notes["A"])

    def test_zero_vwap_or_price_fail_safe(self) -> None:
        item = _item("A", metrics={"close": 10000, "vwap": 0})
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.live_quotes = {"A": 10050}
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={
                "entry_zone_gate": True,
                "entry_zone_below_pct": 3.0,
                "entry_zone_require_live_intraday": True,
                "close_max_vwap_premium_pct": 1.5,
                "tape_fail_closed_intraday": True,
            },
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "trading.recm_total_rules.session_act_phase", return_value="close_guard"
        ):
            apply_entry_zone_gate(result, market_open=True)
        self.assertEqual(item.log_action, "buy_ok")
        self.assertIn("ENTRY_ZONE", result.rule_notes["A"])


class SummaryFormatTest(unittest.TestCase):
    def test_telegram_summary_emoji_free(self) -> None:
        result = TotalResult("0", "c", 1, "pullback", {})
        result.live_scanned = 8
        result.live_passed = 5
        result.close_tightened_demotes = 1
        result.rule_notes = {"A": "CLOSE_VWAP_CHASE(+2.1%)", "B": "LIVE_SCAN_CAP"}
        result.timing_phase = "close_guard"
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={
                "live_check_top_n": 5,
                "live_check_max_scan": 12,
                "tape_close_min_strength": 105.0,
                "close_max_vwap_premium_pct": 1.5,
            },
        ):
            text = format_backfill_close_guard_summary(result)
        self.assertIn("[1] 통합추천 실전룰 백필 및 마감가드 점검", text)
        self.assertIn("====================", text)
        self.assertIn("*", text)
        self.assertIn("-", text)
        self.assertIn(">", text)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF]", text))


if __name__ == "__main__":
    unittest.main()
