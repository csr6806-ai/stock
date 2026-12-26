"""매수 추격 취소 실패 · OSO 오류 · 추적 키 · PANIC/VWAP/호가 강등."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading import buy_followup as bf
from trading.buy_followup import BuyFollowupJob, evaluate_followup_action


def _job(**kw) -> BuyFollowupJob:
    base = dict(
        host="h",
        stk_cd="005930",
        stk_nm="삼성전자",
        ord_no="0001234",
        ord_qty=5,
        ord_uv=10000,
        qty_before=0,
        oso_keys_before=frozenset(),
        strategy="telegram",
        orig_order_price=10000,
        signal_ts=1.0,
    )
    base.update(kw)
    return BuyFollowupJob(**base)


_GUARDS = {
    "enabled": True,
    "max_chase_pct": 1.2,
    "followup_max_chase_pct": 1.2,
    "max_spread_ticks": 3,
    "allow_market_fallback": True,
    "max_followup_steps": 1,
    "followup_rest_on_max_chase": False,
    "followup_max_age_sec": 300,
    "followup_check_vi": False,
    "followup_fail_closed": True,
    "followup_vwap_optional_on_miss": True,
}


class CancelBlocksReorderTest(unittest.TestCase):
    def test_failed_cancel_does_not_reorder(self) -> None:
        job = _job()
        with mock.patch("trading.buy_followup.get_buy_time_settings", return_value=(1, "market")), mock.patch(
            "trading.buy_followup.get_buy_followup_guards", return_value=_GUARDS
        ), mock.patch("trading.buy_followup.time.sleep"), mock.patch(
            "trading.buy_followup._is_still_pending",
            return_value=(True, 5, {"ord_pric": "10000", "stex_tp": "1"}),
        ), mock.patch(
            "utils.order_session.current_session",
            return_value=SimpleNamespace(continuous=True),
        ), mock.patch.object(bf, "_current_price", return_value=10040), mock.patch.object(
            bf, "_followup_regime", return_value=None
        ), mock.patch.object(
            bf, "_apply_followup_decision", return_value=("amend", None)
        ), mock.patch.object(
            bf,
            "_check_chase_and_spread_guard",
            return_value=bf.ChaseGuardResult(ok=True, allow_market=True, cur=10040),
        ), mock.patch.object(bf, "_cancel", return_value=False), mock.patch.object(
            bf, "_place_market"
        ) as market, mock.patch.object(bf, "_place_limit") as limit, mock.patch.object(
            bf, "record_buy_followup_outcome"
        ), mock.patch.object(bf, "_notify"):
            bf._run_job(job)
        market.assert_not_called()
        limit.assert_not_called()


class OsoErrorTest(unittest.TestCase):
    def test_fetch_error_is_not_treated_as_fill(self) -> None:
        job = _job()
        with mock.patch("api.ka10075.fn_ka10075", side_effect=RuntimeError("oso down")):
            self.assertIsNone(bf._fetch_oso("h"))
        with mock.patch.object(bf, "_fetch_oso", return_value=None), mock.patch.object(
            bf, "_holding_qty", return_value=0
        ):
            pending, remain, row = bf._is_still_pending("h", job)
        self.assertIsNone(pending)
        self.assertEqual(remain, 0)
        self.assertIsNone(row)

    def test_run_job_retries_unknown_pending_instead_of_ending(self) -> None:
        job = _job()
        calls = {"n": 0}

        def fake_pending(*_a, **_k):
            calls["n"] += 1
            if calls["n"] < 3:
                return (None, 0, None)
            return (False, 0, None)

        with mock.patch("trading.buy_followup.get_buy_time_settings", return_value=(1, "market")), mock.patch(
            "trading.buy_followup.get_buy_followup_guards", return_value={**_GUARDS, "max_followup_steps": 5}
        ), mock.patch("trading.buy_followup.time.sleep"), mock.patch(
            "trading.buy_followup._is_still_pending", side_effect=fake_pending
        ), mock.patch.object(bf, "_followup_regime", return_value=None), mock.patch.object(
            bf, "record_buy_followup_outcome"
        ) as rec, mock.patch.object(bf, "_notify"):
            bf._run_job(job)
        self.assertGreaterEqual(calls["n"], 3)
        statuses = [c.kwargs.get("status") for c in rec.call_args_list]
        self.assertIn("filled", statuses)


class TrackedOrderTest(unittest.TestCase):
    def test_reorder_tracks_new_number_and_worker_discards(self) -> None:
        job = _job()
        bf._tracked_ord.clear()
        bf._tracked_ord.add(bf._track_key(job.ord_no, job.stk_cd))
        seen = {}

        def fake_place(*_a, **_k):
            return "0009999"

        real = bf._retarget_tracked

        def spy(job_arg, new_no):
            real(job_arg, new_no)
            seen["new"] = bf._track_key(new_no, job_arg.stk_cd) in bf._tracked_ord
            seen["old"] = bf._track_key("0001234", job_arg.stk_cd) in bf._tracked_ord

        with mock.patch("trading.buy_followup.get_buy_time_settings", return_value=(1, "market")), mock.patch(
            "trading.buy_followup.get_buy_followup_guards", return_value=_GUARDS
        ), mock.patch("trading.buy_followup.time.sleep"), mock.patch(
            "trading.buy_followup._is_still_pending",
            return_value=(True, 5, {"ord_pric": "10000", "stex_tp": "1"}),
        ), mock.patch(
            "utils.order_session.current_session",
            return_value=SimpleNamespace(continuous=True),
        ), mock.patch.object(bf, "_current_price", return_value=10040), mock.patch.object(
            bf, "_followup_regime", return_value=None
        ), mock.patch.object(bf, "_apply_followup_decision", return_value=("amend", None)), mock.patch.object(
            bf,
            "_check_chase_and_spread_guard",
            return_value=bf.ChaseGuardResult(ok=True, allow_market=True, cur=10040),
        ), mock.patch.object(bf, "_cancel", return_value=True), mock.patch.object(
            bf, "_place_market", side_effect=fake_place
        ), mock.patch.object(bf, "_retarget_tracked", side_effect=spy), mock.patch.object(
            bf, "record_buy_followup_outcome"
        ), mock.patch.object(bf, "_notify"):
            bf._run_job(job)
        self.assertTrue(seen.get("new"))
        self.assertFalse(seen.get("old"))
        self.assertNotIn(bf._track_key("0009999", "005930"), bf._tracked_ord)


class PanicAndVwapTest(unittest.TestCase):
    def test_panic_does_not_widen_lower_user_chase(self) -> None:
        limits = bf._effective_followup_limits(
            {"entry_score": 50},
            {
                "followup_max_chase_pct": 0.3,
                "max_chase_pct": 0.3,
                "followup_chase_min_floor_pct": 0.5,
            },
            regime="PANIC",
        )
        self.assertAlmostEqual(limits[0], 0.3)

    def test_vwap_optional_when_vi_check_disabled(self) -> None:
        cfg = {
            "followup_max_age_sec": 300,
            "followup_max_chase_pct": 1.2,
            "max_chase_pct": 1.2,
            "followup_min_rr": 1.3,
            "followup_max_spread_ticks": 3,
            "max_spread_ticks": 3,
            "followup_vwap_max_premium_pct": 2.5,
            "followup_check_vi": False,
            "followup_fail_closed": True,
            "followup_vwap_optional_on_miss": True,
        }
        with mock.patch("utils.trade_costs.roundtrip_cost_pct", return_value=0.3):
            result = evaluate_followup_action(
                orig_order_price=10000.0,
                proposed_price=10050.0,
                signal_ts=1_000.0,
                now_ts=1_060.0,
                stop_price=9500.0,
                target_price=11000.0,
                vwap_price=None,
                best_bid=10040.0,
                best_ask=10050.0,
                tick_size=10.0,
                vi_hard_blocked=None,
                cfg=cfg,
            )
        self.assertNotEqual(result.action, "HOLD_DATA_MISSING")


class SpreadDemoteTest(unittest.TestCase):
    def test_missing_spread_demotes_to_limit(self) -> None:
        job = _job()
        guards = {**_GUARDS, "allow_market_fallback": True}
        with mock.patch.object(bf, "_current_price", return_value=10040), mock.patch.object(
            bf, "_live_spread_ticks", return_value=None
        ):
            result = bf._check_chase_and_spread_guard("h", job, 10000.0, 10040, guards, cur=10040)
        self.assertTrue(result.ok)
        self.assertFalse(result.allow_market)


class OutcomeLockTest(unittest.TestCase):
    def test_concurrent_outcome_lines_stay_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "buy_followup_outcomes.jsonl"
            with mock.patch.object(bf, "_OUTCOME_PATH", path):
                threads = [
                    threading.Thread(
                        target=bf.record_buy_followup_outcome,
                        kwargs={"status": "filled", "code": "005930", "detail": f"n{i}"},
                    )
                    for i in range(20)
                ]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
            lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 20)
        for line in lines:
            json.loads(line)


if __name__ == "__main__":
    unittest.main()
