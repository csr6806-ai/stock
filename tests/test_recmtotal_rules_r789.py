"""recmtotal R7 유동성 · R8 추매불가 · R9 진입규칙.  python -m unittest tests.test_recmtotal_rules_r789"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.recm_scoring import ScaleIn
from trading.recm_total import TotalResult, total_blocks
from trading.recm_total_rules import (
    apply_recmtotal_rules,
    apply_rule_entry_filters,
    apply_scale_operability,
    avg_value20,
    sort_ranked,
)
from trading.signal_log import _score_row


def _inv(values: list[float]) -> list:
    return [SimpleNamespace(value=v, provisional=False) for v in values]


def _item(
    code: str,
    *,
    total: int = 70,
    supply: int = 60,
    values: list[float] | None = None,
    scale: ScaleIn | None = None,
    plan: dict | None = None,
    metrics: dict | None = None,
    name: str | None = None,
) -> SimpleNamespace:
    br = SimpleNamespace(supply_100=supply, chart_100=50, aux_100=55, total=total)
    ch = SimpleNamespace(
        code=code,
        name=name or code,
        raw_total=50,
        scale_in=scale,
        plan=plan or {"entry": 10000, "stop": 9500, "target": 11000, "rr": 2.0, "low_reward": False},
        metrics=metrics or {"close": 10000, "gap_ma20": 0.5},
        market="0",
        panic_buy=None,
    )
    item = SimpleNamespace(
        chart=ch,
        data=SimpleNamespace(investor=_inv(values or [100.0])),
        sd=SimpleNamespace(total=supply),
        total=total,
        score_breakdown=lambda **_k: br,
    )
    return item


class LiquiditySortTest(unittest.TestCase):
    def test_avg_value20(self) -> None:
        item = _item("A", values=[10, 20, 30])
        self.assertAlmostEqual(avg_value20(item), 20.0)

    def test_sort_liquidity_tiebreak(self) -> None:
        a = _item("A", total=70, supply=60, values=[50])
        b = _item("B", total=70, supply=60, values=[200])
        c = _item("C", total=65, supply=80, values=[999])
        ranked = sort_ranked([a, b, c])
        self.assertEqual([i.chart.code for i in ranked], ["B", "A", "C"])


class ScaleOperabilityTest(unittest.TestCase):
    def test_blocked_demoted_and_tagged(self) -> None:
        ok = _item("OK", total=72, values=[100])
        blocked = _item(
            "BLK",
            total=80,
            values=[500],
            scale=ScaleIn("blocked", reason="물타기 금지", qty=10, avg_price=1000),
        )
        result = TotalResult("0", "cond", 2, "pullback", {})
        result.ranked = [blocked, ok]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"scale_operability": True, "rule_entry_filter": False},
        ):
            apply_scale_operability(result)
        self.assertEqual(result.ranked[0].chart.code, "OK")
        self.assertEqual(result.ranked[1].chart.code, "BLK")
        self.assertEqual(blocked.log_action, "buy_block")
        self.assertIn("매수불가", result.rule_notes["BLK"])
        self.assertIn("추매불가", result.rule_summary)

    def test_disabled(self) -> None:
        blocked = _item(
            "BLK",
            total=80,
            scale=ScaleIn("locked", reason="비중", qty=1, avg_price=1),
        )
        result = TotalResult("0", "cond", 1, "pullback", {})
        result.ranked = [blocked]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"scale_operability": False},
        ):
            apply_scale_operability(result)
        self.assertFalse(result.rule_notes)
        self.assertFalse(hasattr(blocked, "log_action") and blocked.log_action)


class RuleEntryFilterTest(unittest.TestCase):
    def test_chase_weak_rr_plan_fail(self) -> None:
        chase = _item("CH", total=75, metrics={"close": 10000, "gap_ma20": 6.0})
        weak = _item(
            "WK",
            total=74,
            plan={"entry": 10000, "stop": 9900, "target": 10050, "rr": 0.5, "low_reward": True},
            metrics={"close": 10000, "gap_ma20": 0.0},
        )
        fail = _item(
            "PF",
            total=73,
            plan={"entry": 10000, "stop": 0, "target": 0, "rr": 0, "low_reward": False},
            metrics={"close": 10000, "gap_ma20": 0.0},
        )
        ok = _item("OK", total=72, metrics={"close": 10000, "gap_ma20": 0.5})
        result = TotalResult("0", "cond", 4, "pullback", {})
        result.ranked = [chase, weak, fail, ok]
        cfg = {
            "scale_operability": False,
            "rule_entry_filter": True,
            "chase_gap_pct": 4.0,
            "min_plan_rr": 1.5,
        }
        with (
            mock.patch("trading.recm_total_rules.get_recmtotal_settings", return_value=cfg),
            mock.patch("trading.recm_total_rules.get_entry_guard", return_value={"min_rr": 1.5, "gap_pct": 4.0}),
            mock.patch("utils.settings.get_auto_buy_settings", return_value={"min_score": 60}),
        ):
            apply_rule_entry_filters(result)
        self.assertIn("CHASE", result.rule_notes["CH"])
        self.assertIn("WEAK_RR", result.rule_notes["WK"])
        self.assertIn("PLAN_FAIL", result.rule_notes["PF"])
        self.assertEqual(ok.log_action, "buy_ok")
        self.assertEqual(result.ranked[-1].chart.code in ("CH", "WK", "PF"), True)
        # OK should float above demoted tags
        self.assertEqual(result.ranked[0].chart.code, "OK")


class ApplyRulesAndReportTest(unittest.TestCase):
    def test_apply_recmtotal_rules_pipeline(self) -> None:
        thin = _item("THIN", total=70, supply=60, values=[10])
        fat = _item("FAT", total=70, supply=60, values=[300])
        result = TotalResult("0", "cond", 2, "pullback", {})
        result.ranked = sort_ranked([thin, fat])
        self.assertEqual(result.ranked[0].chart.code, "FAT")
        cfg = {
            "scale_operability": True,
            "rule_entry_filter": True,
            "chase_gap_pct": 4.0,
            "min_plan_rr": 1.5,
        }
        with (
            mock.patch("trading.recm_total_rules.get_recmtotal_settings", return_value=cfg),
            mock.patch("trading.recm_total_rules.get_entry_guard", return_value={"min_rr": 1.5, "gap_pct": 4.0}),
            mock.patch("utils.settings.get_auto_buy_settings", return_value={"min_score": 60}),
        ):
            apply_recmtotal_rules(result)
        self.assertEqual(result.ranked[0].log_action, "buy_ok")

    def test_total_blocks_excludes_buy_block(self) -> None:
        ok = _item("OK", total=72, name="정상")
        ok.log_action = "buy_ok"
        ok.log_note = "총점 72≥60"
        bad = _item("BD", total=80, name="차단")
        bad.log_action = "buy_block"
        bad.log_note = "매수불가 — 추매 차단"
        result = TotalResult("0", "cond", 2, "pullback", {})
        result.ranked = [bad, ok]
        result.rule_notes = {"BD": "매수불가 — 추매 차단"}
        result.rule_summary = "추매불가 1"
        result.found = 2
        tags: list[str] = []

        def _capture(rank, item, **kw):
            tags.append(kw.get("buy_tag", ""))
            return "ITEM"

        with (
            mock.patch("utils.settings.get_auto_buy_settings", return_value={"min_score": 60}),
            mock.patch("trading.recm_total.format_total_item_report", side_effect=_capture),
            mock.patch("trading.recm_total.market_panel_html", return_value="MKT"),
            mock.patch("trading.recm_total.condition_label", return_value="cond"),
            mock.patch("trading.recm_total.panic_items", return_value=[]),
        ):
            blocks = total_blocks(result, top_n=2)
        text = "\n".join(blocks)
        self.assertIn("규칙필터", text)
        self.assertIn("후보 1종목", text)
        self.assertTrue(any("auto buy 제외" in t for t in tags))
        self.assertTrue(any("auto buy 후보" in t for t in tags))

    def test_score_row_action_note(self) -> None:
        item = _item("A", total=70)
        item.log_action = "buy_ok"
        item.log_note = "총점 70≥60"
        item.chart.metrics = {"close": 1234}
        row = _score_row("recmtotal", item)
        self.assertEqual(row["action"], "buy_ok")
        self.assertIn("70", row["note"])


class SettingsTest(unittest.TestCase):
    def test_get_recmtotal_settings_keys(self) -> None:
        from utils.settings import get_recmtotal_settings

        cfg = get_recmtotal_settings()
        self.assertIn("scale_operability", cfg)
        self.assertIn("rule_entry_filter", cfg)
        self.assertIn("chase_gap_pct", cfg)
        self.assertIn("min_plan_rr", cfg)
        self.assertIn("live_entry_check", cfg)
        self.assertIn("session_act_gate", cfg)
        self.assertIn("signal_max_age_sec", cfg)


if __name__ == "__main__":
    unittest.main()
