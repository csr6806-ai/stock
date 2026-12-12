"""recmtotal R13 tape · R14 entry zone · R15 sector crowd."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.recm_total import TotalResult
from trading.recm_total_rules import (
    apply_entry_zone_gate,
    apply_sector_crowd,
    apply_tape_confirm,
)


def _item(
    code: str,
    *,
    total: int = 70,
    plan: dict | None = None,
    metrics: dict | None = None,
    liquidity=None,
    sector_name: str = "반도체",
    log_action: str = "buy_ok",
    sd: int = 60,
) -> SimpleNamespace:
    sector = SimpleNamespace(name=sector_name)
    fit = SimpleNamespace(sector=sector, kind="normal")
    ch = SimpleNamespace(
        code=code,
        name=code,
        plan=plan or {"entry": 10000, "stop": 9500, "target": 11000, "rr": 2.0},
        metrics=metrics or {"close": 10000, "gap_ma20": 0.5},
        liquidity=liquidity,
        sector_fit=fit,
    )
    return SimpleNamespace(
        chart=ch,
        data=SimpleNamespace(investor=[]),
        sd=SimpleNamespace(total=sd),
        total=total,
        log_action=log_action,
        log_note="",
    )


class TapeConfirmTest(unittest.TestCase):
    def test_pace_wait(self) -> None:
        liq = SimpleNamespace(pace=0.2, strength=110.0, spread_ticks=1)
        item = _item("A", liquidity=liq)
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"tape_confirm": True, "tape_min_strength": 95},
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"min_value_pace": 0.5, "max_spread_ticks": 3},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_tape_confirm(result)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("TAPE_WAIT", result.rule_notes["A"])

    def test_tape_ok_and_skip(self) -> None:
        ok = _item("OK", liquidity=SimpleNamespace(pace=1.2, strength=105.0, spread_ticks=1))
        skip = _item("SK", liquidity=None)
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [ok, skip]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"tape_confirm": True, "tape_min_strength": 95},
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"min_value_pace": 0.5, "max_spread_ticks": 3},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_tape_confirm(result, market_open=False)
        self.assertEqual(ok.log_action, "buy_ok")
        self.assertIn("TAPE_OK", result.rule_notes["OK"])
        self.assertEqual(skip.log_action, "buy_ok")
        self.assertIn("TAPE_SKIP", result.rule_notes["SK"])


class EntryZoneTest(unittest.TestCase):
    def test_entry_zone_ok(self) -> None:
        item = _item("A", metrics={"close": 10050})
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.live_quotes = {"A": 10050}
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"entry_zone_gate": True, "entry_zone_below_pct": 3.0},
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_entry_zone_gate(result)
        self.assertEqual(item.log_action, "buy_ok")
        self.assertIn("ENTRY_ZONE", result.rule_notes["A"])

    def test_dip_wait(self) -> None:
        # entry 10000 · band 하단 -3%=9700 · stop 9500 → 9600은 손절 위·밴드 아래
        item = _item("B", metrics={"close": 9600})
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.live_quotes = {"B": 9600}
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"entry_zone_gate": True, "entry_zone_below_pct": 3.0},
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_entry_zone_gate(result)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("DIP_WAIT", result.rule_notes["B"])

    def test_below_stop_blocks(self) -> None:
        item = _item("C", plan={"entry": 10000, "stop": 9500, "target": 11000})
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.live_quotes = {"C": 9400}
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"entry_zone_gate": True, "entry_zone_below_pct": 3.0},
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_entry_zone_gate(result)
        self.assertEqual(item.log_action, "buy_block")
        self.assertIn("BELOW_STOP", result.rule_notes["C"])


class SectorCrowdTest(unittest.TestCase):
    def test_keeps_top_n(self) -> None:
        a = _item("A", total=80, sd=70)
        b = _item("B", total=75, sd=65)
        c = _item("C", total=72, sd=60)
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [a, b, c]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"sector_crowd_gate": True, "crowd_keep_n": 2},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_sector_crowd(result)
        self.assertEqual(a.log_action, "buy_ok")
        self.assertEqual(b.log_action, "buy_ok")
        self.assertEqual(c.log_action, "observe")
        self.assertIn("CROWD", result.rule_notes["C"])
        self.assertIn("섹터과밀", result.rule_summary)


if __name__ == "__main__":
    unittest.main()
