"""일부 체결 뒤 잔량 취소로 1주만 남지 않게 하는 단위 테스트."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading import buy_followup as bf
from trading.buy_followup import BuyFollowupJob, FollowupEvalResult
from trading.fractional_manager import SIDE_BUY, FractionalOrderManager, PendingOrder


def _job(**kw) -> BuyFollowupJob:
    base = dict(
        host="h",
        stk_cd="430690",
        stk_nm="한싹",
        ord_no="0212212",
        ord_qty=327,
        ord_uv=4635,
        qty_before=0,
        oso_keys_before=frozenset(),
        strategy="auto_buy",
        orig_order_price=4635,
        stop_price=4355,
        target_price=5242,
        entry_score=60,
    )
    base.update(kw)
    return BuyFollowupJob(**base)


class RestingLimitWaitTest(unittest.TestCase):
    def test_keeps_order_when_last_price_is_not_above_limit(self) -> None:
        job = _job()
        guards = {
            "enabled": True,
            "max_chase_pct": 1.2,
            "max_spread_ticks": 3,
            "allow_market_fallback": True,
            "max_followup_steps": 1,
            "followup_rest_on_max_chase": True,
            "followup_max_age_sec": 300,
            "followup_min_rr": 2.0,
        }
        with mock.patch(
            "trading.buy_followup.get_buy_time_settings", return_value=(1, "market")
        ), mock.patch(
            "trading.buy_followup.get_buy_followup_guards", return_value=guards
        ), mock.patch(
            "trading.buy_followup.time.sleep"
        ), mock.patch(
            "trading.buy_followup._is_still_pending",
            return_value=(True, 326, {"ord_pric": "4635", "stex_tp": "1"}),
        ), mock.patch(
            "utils.order_session.current_session",
            return_value=SimpleNamespace(continuous=True),
        ), mock.patch.object(
            bf, "_current_price", return_value=4625
        ), mock.patch.object(
            bf, "_cancel", return_value=True
        ) as cancel, mock.patch.object(
            bf, "_place_limit"
        ) as lim, mock.patch.object(
            bf, "_place_market"
        ) as mkt, mock.patch.object(
            bf, "_notify"
        ), mock.patch.object(
            bf, "_followup_regime", return_value=None
        ):
            bf._run_job(job)
        cancel.assert_not_called()
        lim.assert_not_called()
        mkt.assert_not_called()


class ChaseKeepsRestingOrderTest(unittest.TestCase):
    def test_low_rr_on_chase_price_holds_original_limit(self) -> None:
        job = _job()
        chase_fail = FollowupEvalResult("CANCEL_LOW_RR", "실질R:R 1.97 < 기준 2", effective_rr=1.97)
        resting_ok = FollowupEvalResult("AMEND_PRICE", "가드 통과", effective_rr=2.02)
        guards = {"enabled": True, "followup_min_rr": 2.0}

        def _eval(**kw):
            if float(kw.get("proposed_price") or 0) > 4635:
                return chase_fail
            return resting_ok

        with mock.patch.object(bf, "evaluate_followup_action", side_effect=_eval), mock.patch.object(
            bf,
            "_fetch_followup_market",
            return_value={
                "vwap_price": 4600,
                "best_bid": 4620,
                "best_ask": 4625,
                "vi_hard_blocked": False,
            },
        ), mock.patch.object(bf, "_followup_regime", return_value=None), mock.patch.object(
            bf, "_cancel"
        ) as cancel:
            decision, ev = bf._apply_followup_decision(
                job,
                proposed_price=4640,
                remain=326,
                row={"ord_pric": "4635"},
                guards=guards,
                label="한싹(430690)",
                cur=4640,
            )
        self.assertEqual(decision, "hold")
        self.assertEqual(ev.action, "AMEND_PRICE")
        cancel.assert_not_called()

    def test_cancels_when_resting_limit_also_fails_rr(self) -> None:
        job = _job()
        fail = FollowupEvalResult("CANCEL_LOW_RR", "실질R:R 0.87 < 기준 2", effective_rr=0.87)
        guards = {"enabled": True, "followup_min_rr": 2.0, "max_chase_pct": 1.2, "max_spread_ticks": 3}
        with mock.patch.object(bf, "evaluate_followup_action", return_value=fail), mock.patch.object(
            bf,
            "_fetch_followup_market",
            return_value={
                "vwap_price": 4600,
                "best_bid": 4640,
                "best_ask": 4645,
                "vi_hard_blocked": False,
            },
        ), mock.patch.object(bf, "_followup_regime", return_value=None), mock.patch.object(
            bf, "_cancel", return_value=True
        ) as cancel, mock.patch.object(bf, "_notify"):
            decision, _ev = bf._apply_followup_decision(
                job,
                proposed_price=4640,
                remain=326,
                row={"ord_pric": "4635"},
                guards=guards,
                label="한싹(430690)",
                cur=4640,
            )
        self.assertEqual(decision, "cancel")
        cancel.assert_called()


class PartialBuyFillTest(unittest.TestCase):
    def test_partial_buy_with_remainder_does_not_advance_step(self) -> None:
        mgr = FractionalOrderManager()
        order = PendingOrder("0212212", SIDE_BUY, 327, 3, 0, "2026-12-21T14:34:27")
        with mock.patch.object(mgr, "_pending_orders", return_value=[("430690", order)]), mock.patch.object(
            mgr, "_fill_progress", return_value=(1, 326)
        ), mock.patch.object(mgr, "_apply_fill") as apply:
            mgr.check_fills_once("h")
        apply.assert_not_called()

    def test_partial_buy_applies_after_remainder_is_gone(self) -> None:
        mgr = FractionalOrderManager()
        order = PendingOrder("0212212", SIDE_BUY, 327, 3, 0, "2026-12-21T14:34:27")
        with mock.patch.object(mgr, "_pending_orders", return_value=[("430690", order)]), mock.patch.object(
            mgr, "_fill_progress", return_value=(1, 0)
        ), mock.patch.object(mgr, "_apply_fill") as apply:
            mgr.check_fills_once("h")
        apply.assert_called_once_with("430690", "0212212", 1, "체결 확인")


if __name__ == "__main__":
    unittest.main()
