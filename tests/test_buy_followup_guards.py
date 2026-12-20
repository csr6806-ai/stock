"""미체결 추격정정 evaluate_followup_action 가드 단위 테스트."""

from __future__ import annotations

import re
import unittest
from unittest import mock

from trading.buy_followup import (
    FollowupSessionStats,
    evaluate_followup_action,
    format_followup_guard_summary,
    reset_followup_session_stats,
)


_CFG = {
    "enabled": True,
    "followup_max_age_sec": 300,
    "followup_max_chase_pct": 1.2,
    "max_chase_pct": 1.2,
    "followup_min_rr": 1.3,
    "followup_max_spread_ticks": 3,
    "max_spread_ticks": 3,
    "followup_vwap_max_premium_pct": 2.5,
    "followup_check_vi": True,
    "followup_fail_closed": True,
}


def _eval(**kw):
    base = dict(
        orig_order_price=10000.0,
        proposed_price=10050.0,
        signal_ts=1_000.0,
        now_ts=1_060.0,
        stop_price=9500.0,
        target_price=11000.0,
        vwap_price=9900.0,
        best_bid=10040.0,
        best_ask=10050.0,
        tick_size=10.0,
        vi_hard_blocked=False,
        cfg=dict(_CFG),
    )
    base.update(kw)
    return evaluate_followup_action(**base)


class EvaluateFollowupActionTest(unittest.TestCase):
    def test_amend_price_when_all_guards_pass(self) -> None:
        with mock.patch(
            "utils.trade_costs.roundtrip_cost_pct", return_value=0.3
        ):
            r = _eval()
        self.assertEqual(r.action, "AMEND_PRICE")
        self.assertIsNotNone(r.chase_pct)
        self.assertLessEqual(r.chase_pct or 0, 1.2)

    def test_cancel_stale_when_age_exceeds_max(self) -> None:
        r = _eval(now_ts=1_000.0 + 301.0)
        self.assertEqual(r.action, "CANCEL_STALE")

    def test_cancel_safety_when_vi_hard_blocked(self) -> None:
        r = _eval(vi_hard_blocked=True)
        self.assertEqual(r.action, "CANCEL_SAFETY")

    def test_hold_max_chase(self) -> None:
        # +1.5% chase within age window → HOLD
        r = _eval(proposed_price=10150.0, now_ts=1_050.0)
        self.assertEqual(r.action, "HOLD_MAX_CHASE")

    def test_hold_spread(self) -> None:
        # 5 ticks > 3
        r = _eval(best_bid=10000.0, best_ask=10050.0, tick_size=10.0)
        self.assertEqual(r.action, "HOLD_SPREAD")
        self.assertAlmostEqual(r.spread_ticks or 0, 5.0)

    def test_cancel_vwap_premium(self) -> None:
        r = _eval(vwap_price=9700.0, proposed_price=10050.0)
        # (10050-9700)/9700*100 ≈ 3.61% > 2.5
        self.assertEqual(r.action, "CANCEL_VWAP")

    def test_cancel_low_rr_at_chase_price(self) -> None:
        # tight target vs stop at elevated entry → R:R collapses
        with mock.patch(
            "utils.trade_costs.roundtrip_cost_pct", return_value=0.3
        ):
            r = _eval(
                proposed_price=10050.0,
                stop_price=10000.0,
                target_price=10080.0,
                vwap_price=10000.0,
                best_bid=10040.0,
                best_ask=10050.0,
            )
        self.assertEqual(r.action, "CANCEL_LOW_RR")

    def test_cancel_low_rr_when_proposed_at_or_above_target(self) -> None:
        r = _eval(
            orig_order_price=10950.0,
            proposed_price=11000.0,
            target_price=11000.0,
            stop_price=10000.0,
            vwap_price=10800.0,
            best_bid=10980.0,
            best_ask=11000.0,
            tick_size=50.0,
        )
        self.assertEqual(r.action, "CANCEL_LOW_RR")

    def test_hold_data_missing_fail_closed_zero_tick(self) -> None:
        r = _eval(tick_size=0)
        self.assertEqual(r.action, "HOLD_DATA_MISSING")

    def test_hold_data_missing_fail_closed_no_quote(self) -> None:
        r = _eval(best_bid=None, best_ask=None)
        self.assertEqual(r.action, "HOLD_DATA_MISSING")

    def test_hold_data_missing_fail_closed_no_vwap(self) -> None:
        cfg = {**_CFG, "followup_vwap_optional_on_miss": False}
        r = _eval(vwap_price=None, cfg=cfg)
        self.assertEqual(r.action, "HOLD_DATA_MISSING")

    def test_fail_open_skips_missing_subchecks(self) -> None:
        cfg = {**_CFG, "followup_fail_closed": False}
        with mock.patch(
            "utils.trade_costs.roundtrip_cost_pct", return_value=0.3
        ):
            r = _eval(best_bid=None, best_ask=None, vwap_price=None, cfg=cfg)
        self.assertEqual(r.action, "AMEND_PRICE")


class FollowupSummaryFormatTest(unittest.TestCase):
    def test_summary_has_no_emoji_and_uses_report_markers(self) -> None:
        reset_followup_session_stats()
        stats = FollowupSessionStats(
            tracked=5,
            amended=2,
            cancelled_rr=1,
            cancelled_stale=1,
            held_spread=1,
            chase_pct_sum=0.84,
            rr_sum=3.7,
            rr_n=2,
        )
        text = format_followup_guard_summary(stats)
        self.assertIn("====================", text)
        self.assertIn("[1] 미체결 추격정정 가드 요약", text)
        self.assertIn("* 전체 추적: 5건", text)
        self.assertIn("- 정정실행: 2건", text)
        self.assertIn("- 가드취소: 2건", text)
        self.assertIn("- 호가대기: 1건", text)
        self.assertIn("> 요약:", text)
        # no emoji / surrogate pairs outside ASCII+hangul+punct
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", text))


if __name__ == "__main__":
    unittest.main()
