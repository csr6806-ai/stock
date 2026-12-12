"""장중 recmtotal TAPE/ENTRY ZONE fail-closed 단위 테스트."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.auto_buy import rank_candidates, skip_bucket
from trading.recm_total import TotalResult, format_intraday_entry_verify
from trading.recm_total_rules import (
    _ref_price_with_source,
    apply_entry_zone_gate,
    apply_tape_confirm,
)


def _item(
    code: str,
    *,
    name: str | None = None,
    total: int = 70,
    plan: dict | None = None,
    metrics: dict | None = None,
    liquidity=None,
    log_action: str = "buy_ok",
    sd: int = 60,
) -> SimpleNamespace:
    ch = SimpleNamespace(
        code=code,
        name=name or code,
        plan=plan or {"entry": 10000, "stop": 9500, "target": 11000, "rr": 2.0},
        metrics=metrics or {"close": 10000, "gap_ma20": 0.5},
        liquidity=liquidity,
        sector_fit=None,
        market="",
        scale_in=None,
        panic_buy=None,
        raw_total=50,
        market_adjust=0,
    )
    return SimpleNamespace(
        chart=ch,
        data=SimpleNamespace(investor=[]),
        sd=SimpleNamespace(total=sd),
        total=total,
        log_action=log_action,
        log_note="",
        uncapped_total=total,
        stock_total=total,
        news=None,
        cond_seqs=[],
        score_breakdown=lambda: {},
    )


_TAPE_CFG = {
    "tape_confirm": True,
    "tape_min_strength": 95,
    "tape_fail_closed_intraday": True,
}
_ZONE_CFG = {
    "entry_zone_gate": True,
    "entry_zone_below_pct": 3.0,
    "entry_zone_require_live_intraday": True,
}
_EG = {"min_value_pace": 0.5, "max_spread_ticks": 3, "plan_max_premium_pct": 2.0}


class TapeFailClosedTest(unittest.TestCase):
    def test_intraday_liq_none_demotes(self) -> None:
        item = _item("A", liquidity=None)
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=_TAPE_CFG
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard", return_value=_EG
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_tape_confirm(result, market_open=True)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("TAPE_NO_DATA", result.rule_notes["A"])
        self.assertIn("TAPE미확인", result.rule_summary or "")

    def test_intraday_empty_liq_fields_demotes(self) -> None:
        liq = SimpleNamespace(pace=None, strength=None, spread_ticks=None)
        item = _item("B", liquidity=liq)
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=_TAPE_CFG
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard", return_value=_EG
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_tape_confirm(result, market_open=True)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("TAPE_NO_DATA", result.rule_notes["B"])

    def test_after_hours_liq_none_keeps_tape_skip(self) -> None:
        item = _item("C", liquidity=None)
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=_TAPE_CFG
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard", return_value=_EG
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_tape_confirm(result, market_open=False)
        self.assertEqual(item.log_action, "buy_ok")
        self.assertIn("TAPE_SKIP", result.rule_notes["C"])
        self.assertNotIn("TAPE_NO_DATA", result.rule_notes["C"])

    def test_fail_closed_off_keeps_skip_intraday(self) -> None:
        cfg = {**_TAPE_CFG, "tape_fail_closed_intraday": False}
        item = _item("D", liquidity=None)
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=cfg
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard", return_value=_EG
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_tape_confirm(result, market_open=True)
        self.assertEqual(item.log_action, "buy_ok")
        self.assertIn("TAPE_SKIP", result.rule_notes["D"])


class EntryZoneLiveTest(unittest.TestCase):
    def test_intraday_no_live_demotes(self) -> None:
        item = _item("Z", metrics={"close": 10050})
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.live_quotes = {}
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=_ZONE_CFG
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard", return_value=_EG
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_entry_zone_gate(result, market_open=True)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("ZONE_NO_LIVE", result.rule_notes["Z"])
        self.assertIn("시세미확인", result.rule_summary or "")

    def test_after_hours_close_fallback_ok(self) -> None:
        item = _item("Y", metrics={"close": 10050})
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.live_quotes = {}
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings", return_value=_ZONE_CFG
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard", return_value=_EG
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ):
            apply_entry_zone_gate(result, market_open=False)
        self.assertEqual(item.log_action, "buy_ok")
        self.assertIn("ENTRY_ZONE", result.rule_notes["Y"])

    def test_ref_price_with_source(self) -> None:
        item = _item("X", metrics={"close": 9000})
        result = TotalResult("0", "c", 1, "pullback", {})
        result.live_quotes = {"X": 10100}
        px, live = _ref_price_with_source(result, item)
        self.assertEqual(px, 10100.0)
        self.assertTrue(live)
        result.live_quotes = {}
        px2, live2 = _ref_price_with_source(result, item)
        self.assertEqual(px2, 9000.0)
        self.assertFalse(live2)


class SettingsFallbackTest(unittest.TestCase):
    def test_missing_keys_default_true(self) -> None:
        from utils.settings import get_recmtotal_settings

        with mock.patch(
            "utils.settings.load_settings",
            return_value={"recmtotal": {"tape_confirm": True}},
        ):
            cfg = get_recmtotal_settings()
        self.assertTrue(cfg["tape_fail_closed_intraday"])
        self.assertTrue(cfg["entry_zone_require_live_intraday"])


class AutoBuySkipAlignTest(unittest.TestCase):
    def test_rank_candidates_skips_demoted(self) -> None:
        item = _item("S", name="시세미확인주")
        item.log_action = "observe"
        item.log_note = "ZONE_NO_LIVE(실시간시세미확인)"
        with mock.patch("trading.auto_buy.score_columns", return_value={}):
            cands = rank_candidates([item])  # type: ignore[arg-type]
        self.assertEqual(len(cands), 1)
        self.assertTrue(cands[0].skip.startswith("규칙 강등"))
        self.assertIn("ZONE_NO_LIVE", cands[0].skip)
        self.assertEqual(skip_bucket(cands[0].skip), "장중시세·유동성")


class ReportFormatTest(unittest.TestCase):
    def test_verify_report_format(self) -> None:
        item = _item("005930", name="삼성전자")
        item.log_action = "observe"
        item.log_note = "ZONE_NO_LIVE(실시간시세미확인)"
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.rule_notes = {"005930": "ZONE_NO_LIVE(실시간시세미확인)"}
        text = format_intraday_entry_verify(result)
        self.assertIn("[1] 장중 추천 진입 검증(TAPE / ENTRY ZONE)", text)
        self.assertIn("시세미확인 1건", text)
        self.assertIn("삼성전자(005930) - ZONE_NO_LIVE(실시간시세미확인)", text)
        self.assertIn("맹목적 매수 통과 차단 완료", text)
        self.assertEqual(format_intraday_entry_verify(TotalResult("0", "c", 0, "pullback", {})), "")


if __name__ == "__main__":
    unittest.main()
