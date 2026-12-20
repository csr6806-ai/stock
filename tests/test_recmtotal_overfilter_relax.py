"""recmtotal 과보수 필터 완화 · 중복 강등 방지.
python -m unittest tests.test_recmtotal_overfilter_relax
"""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.recm_total import TotalResult
from trading.recm_total_rules import (
    _chase_gap_limit,
    _close_guard_limits,
    _timing_demote_cap,
    apply_entry_zone_gate,
    apply_live_entry_check,
    apply_rule_entry_filters,
    apply_sector_crowd,
    apply_tape_confirm,
    format_backfill_close_guard_summary,
)


def _item(
    code: str,
    *,
    total: float = 70,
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
        plan=plan or {"entry": 10000, "stop": 9500, "target": 11000, "rr": 2.0, "low_reward": False},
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


def _result(*items, regime: str = "") -> TotalResult:
    result = TotalResult("0", "c", len(items), "pullback", {})
    result.ranked = list(items)
    if regime:
        result.regime = regime
    return result


class ChaseGapUnifyTest(unittest.TestCase):
    def test_unified_chase_gap_pct_passes_3_4_pct(self) -> None:
        item = _item("G", total=78, metrics={"close": 10000, "gap_ma20": 3.4})
        result = _result(item)
        cfg = {"rule_entry_filter": True, "min_plan_rr": 1.5}
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=cfg
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"min_rr": 1.5, "gap_pct": 4.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_rule_entry_filters(result)
        self.assertNotIn("CHASE", result.rule_notes.get("G", ""))
        self.assertEqual(item.log_action, "buy_ok")
        self.assertEqual(_chase_gap_limit(cfg, {"gap_pct": 4.0}), 4.0)
        self.assertEqual(_chase_gap_limit({}, {}), 4.0)

        live_item = _item("L", total=78, metrics={"close": 10000, "gap_ma20": 3.4})
        live = _result(live_item)
        live_cfg = {
            "live_entry_check": True,
            "live_check_top_n": 1,
            "live_check_max_scan": 16,
        }
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=live_cfg
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0, "max_change_pct": 8.0, "gap_pct": 4.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "api.ka10001.fn_ka10001", return_value={"cur_prc": "10050", "flu_rt": "0.5"}
        ):
            apply_live_entry_check(live, host="h")
        self.assertEqual(live.live_scanned, 1)
        self.assertNotIn("CHASE_LIVE", live.rule_notes.get("L", ""))
        self.assertEqual(live_item.log_action, "buy_ok")


class TimingDemoteDedupeTest(unittest.TestCase):
    def test_timing_demote_not_stacked_twice(self) -> None:
        weak = _item(
            "A",
            total=78,
            liquidity=SimpleNamespace(pace=0.2, strength=110.0, spread_ticks=1),
            metrics={"close": 10300, "gap_ma20": 0.5},
        )
        clean = _item("B", total=70, liquidity=SimpleNamespace(pace=1.2, strength=110.0, spread_ticks=1))
        result = _result(weak, clean)
        result.live_quotes = {"A": 10300, "B": 10050}
        result._timing_demote_cap = 1
        result._timing_demote_count = {}
        result._timing_frozen_notes = {}
        result._timing_last_notes = {}
        tape_cfg = {"tape_confirm": True, "tape_min_strength": 95, "tape_fail_closed_intraday": True}
        zone_cfg = {
            "entry_zone_gate": True,
            "entry_zone_below_pct": 3.0,
            "entry_zone_require_live_intraday": True,
        }
        with mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"min_value_pace": 0.5, "max_spread_ticks": 3, "plan_max_premium_pct": 2.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "trading.recm_total_rules.session_act_phase", return_value="active"
        ):
            with mock.patch(
                "trading.recm_total_rules.get_recmtotal_settings", return_value=tape_cfg
            ):
                apply_tape_confirm(result, market_open=True)
            # 존 게이트가 같은 종목을 다시 볼 수 있게 매수 가능 상태를 되돌린다.
            weak.log_action = "buy_ok"
            with mock.patch(
                "trading.recm_total_rules.get_recmtotal_settings", return_value=zone_cfg
            ):
                apply_entry_zone_gate(result, market_open=True)
        note = result.rule_notes.get("A", "")
        self.assertIn("TAPE_WAIT", note)
        self.assertIn("ZONE_HIGH", note)
        self.assertEqual(result._timing_demote_count.get("A"), 1)
        self.assertEqual(result.ranked[0].chart.code, "B")
        self.assertEqual(_timing_demote_cap({"max_timing_demotes_per_item": 0}), 1)
        self.assertEqual(_timing_demote_cap({"max_timing_demotes_per_item": -3}), 1)


class CloseGuardRelaxTest(unittest.TestCase):
    def _tape(self, *, regime: str, score: float, strength: float, cfg_extra: dict | None = None):
        item = _item(
            "A",
            total=score,
            liquidity=SimpleNamespace(pace=1.2, strength=strength, spread_ticks=1),
        )
        result = _result(item, regime=regime)
        cfg = {
            "tape_confirm": True,
            "tape_min_strength": 95,
            "tape_close_min_strength": 105.0,
            "tape_fail_closed_intraday": True,
            "close_guard_bull_strength_relax": 5.0,
            "close_guard_high_score_min": 75.0,
        }
        if cfg_extra:
            cfg.update(cfg_extra)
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
            apply_tape_confirm(result, market_open=True, regime=regime or None)
        return item, result

    def _zone(self, *, regime: str, score: float, live: int):
        item = _item(
            "A",
            total=score,
            metrics={"close": live, "vwap": 10000},
            plan={"entry": 10000, "stop": 9500, "target": 11000},
        )
        result = _result(item, regime=regime)
        result.live_quotes = {"A": live}
        cfg = {
            "entry_zone_gate": True,
            "entry_zone_below_pct": 3.0,
            "entry_zone_require_live_intraday": True,
            "close_max_vwap_premium_pct": 1.5,
            "close_guard_bull_vwap_bonus_pct": 0.5,
            "close_guard_high_score_min": 75.0,
        }
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=cfg
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "trading.recm_total_rules.session_act_phase", return_value="close_guard"
        ):
            apply_entry_zone_gate(result, market_open=True, regime=regime or None)
        return item, result

    def test_close_guard_relaxes_only_in_bull_high_score(self) -> None:
        item, result = self._tape(regime="BULL", score=78, strength=102.0)
        self.assertEqual(item.log_action, "buy_ok")
        self.assertNotIn("TAPE_WAIT", result.rule_notes.get("A", ""))

        item, result = self._tape(regime="SIDEWAYS", score=78, strength=102.0)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("105", result.rule_notes["A"])

        item, result = self._tape(regime="BULL", score=65, strength=102.0)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("105", result.rule_notes["A"])

        item, _result_obj = self._tape(regime="", score=78, strength=102.0)
        self.assertEqual(item.log_action, "observe")

        # +1.8% VWAP: BULL 고확신은 +2.0%까지 허용, SIDEWAYS/저점수는 +1.5%에서 차단
        item, result = self._zone(regime="BULL", score=78, live=10180)
        self.assertEqual(item.log_action, "buy_ok")
        self.assertNotIn("CLOSE_VWAP_CHASE", result.rule_notes.get("A", ""))

        item, result = self._zone(regime="BEAR", score=78, live=10180)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("CLOSE_VWAP_CHASE", result.rule_notes["A"])
        self.assertIn("1.5", result.rule_notes["A"])

        item, result = self._zone(regime="BULL", score=65, live=10180)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("1.5", result.rule_notes["A"])

        limits = _close_guard_limits(
            {
                "tape_min_strength": 95,
                "tape_close_min_strength": 105.0,
                "close_max_vwap_premium_pct": 1.5,
                "close_guard_bull_strength_relax": 5.0,
                "close_guard_bull_vwap_bonus_pct": 0.5,
                "close_guard_high_score_min": 75.0,
            },
            regime="BULL",
            score=78,
        )
        self.assertEqual(limits, (100.0, 2.0))

    def test_close_guard_strength_never_drops_below_tape_min(self) -> None:
        strength, _vwap = _close_guard_limits(
            {
                "tape_min_strength": 95,
                "tape_close_min_strength": 105.0,
                "close_max_vwap_premium_pct": 1.5,
                "close_guard_bull_strength_relax": 40.0,
                "close_guard_high_score_min": 75.0,
            },
            regime="BULL",
            score=90,
        )
        self.assertGreaterEqual(strength, 95.0)
        self.assertEqual(strength, 95.0)
        item, result = self._tape(
            regime="BULL",
            score=90,
            strength=94.0,
            cfg_extra={"close_guard_bull_strength_relax": 40.0},
        )
        self.assertEqual(item.log_action, "observe")
        self.assertIn("95", result.rule_notes["A"])


class SectorCrowdBullTest(unittest.TestCase):
    def _crowd(self, regime: str) -> list:
        items = [
            _item("A", total=80),
            _item("B", total=75),
            _item("C", total=72),
            _item("D", total=70),
        ]
        result = _result(*items, regime=regime)
        cfg = {"sector_crowd_gate": True, "crowd_keep_n": 2, "crowd_keep_n_bull": 3}
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=cfg
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_sector_crowd(result, regime=regime or None)
        return items

    def test_sector_crowd_allows_3_in_bull_keeps_2_otherwise(self) -> None:
        bull = self._crowd("BULL")
        self.assertEqual([i.log_action for i in bull], ["buy_ok", "buy_ok", "buy_ok", "observe"])
        sideways = self._crowd("SIDEWAYS")
        self.assertEqual(
            [i.log_action for i in sideways], ["buy_ok", "buy_ok", "observe", "observe"]
        )
        bear = self._crowd("BEAR")
        self.assertEqual([i.log_action for i in bear], ["buy_ok", "buy_ok", "observe", "observe"])
        missing = self._crowd("")
        self.assertEqual(
            [i.log_action for i in missing], ["buy_ok", "buy_ok", "observe", "observe"]
        )


class LiveScanBackfillTest(unittest.TestCase):
    def test_live_check_max_scan_backfills_past_12(self) -> None:
        items = [_item(f"R{i}", total=90 - i) for i in range(1, 17)]
        result = _result(*items)

        def _quote(_host, code):
            rank = int(code[1:])
            if rank <= 10:
                return {"cur_prc": "10500", "flu_rt": "1.0"}
            return {"cur_prc": "10050", "flu_rt": "0.5"}

        cfg = {
            "live_entry_check": True,
            "live_check_top_n": 5,
            "live_check_max_scan": 16,
            "chase_gap_pct": 4.0,
        }
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=cfg
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0, "max_change_pct": 8.0, "gap_pct": 4.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "api.ka10001.fn_ka10001", side_effect=_quote
        ):
            apply_live_entry_check(result, host="h")
        self.assertEqual(result.live_scanned, 15)
        self.assertEqual(result.live_passed, 5)
        self.assertEqual(result.ranked[0].chart.code, "R11")


class SummaryFormatTest(unittest.TestCase):
    def test_summary_format_emoji_free(self) -> None:
        result = TotalResult("0", "c", 1, "pullback", {})
        result.live_scanned = 16
        result.live_passed = 5
        result.close_tightened_demotes = 1
        result.rule_notes = {"A": "CLOSE_VWAP_CHASE(+2.1%)", "B": "LIVE_SCAN_CAP"}
        result.timing_phase = "close_guard"
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={
                "live_check_top_n": 5,
                "live_check_max_scan": 16,
                "tape_close_min_strength": 105.0,
                "close_max_vwap_premium_pct": 1.5,
            },
        ):
            text = format_backfill_close_guard_summary(result)
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("*", text)
        self.assertIn("-", text)
        self.assertIn(">", text)
        self.assertIn("스캔상한 16", text)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF]", text))
        self.assertIsNone(re.search(r"[\u2600-\u27BF]", text))


if __name__ == "__main__":
    unittest.main()
