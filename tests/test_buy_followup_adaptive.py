"""미체결 추격정정 적응형 완화·일시누락 복구 단위 테스트."""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace
from unittest import mock

from trading import buy_followup as bf
from trading.buy_followup import (
    BuyFollowupJob,
    FollowupSessionStats,
    _effective_followup_limits,
    clear_followup_snapshot_cache,
    evaluate_followup_action,
    format_followup_adaptive_summary,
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
    "followup_snapshot_retry_count": 1,
    "followup_snapshot_cache_ttl_sec": 45,
    "followup_high_score_min": 75.0,
    "followup_bull_chase_bonus_pct": 0.4,
    "followup_max_chase_hard_cap_pct": 2.0,
    "followup_bull_vwap_bonus_pct": 0.5,
    "followup_rest_on_max_chase": True,
    "followup_vwap_optional_on_miss": True,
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


def _job(**kw) -> BuyFollowupJob:
    base = dict(
        host="h",
        stk_cd="005930",
        stk_nm="삼성전자",
        ord_no="0001234",
        ord_qty=10,
        ord_uv=10000,
        qty_before=0,
        oso_keys_before=frozenset(),
        strategy="auto",
        orig_order_price=10000,
        signal_ts=1_000.0,
        entry_score=80.0,
    )
    base.update(kw)
    return BuyFollowupJob(**base)


class AdaptiveLimitTest(unittest.TestCase):
    def test_bull_high_score_expands_chase_and_vwap_within_hard_cap(self) -> None:
        chase, vwap, rr = _effective_followup_limits(
            _job(entry_score=80.0), _CFG, regime="BULL"
        )
        self.assertAlmostEqual(chase, 1.6)
        self.assertAlmostEqual(vwap, 3.0)
        self.assertAlmostEqual(rr, 1.3)

        capped_cfg = {**_CFG, "followup_bull_chase_bonus_pct": 1.5}
        chase_cap, _, rr_cap = _effective_followup_limits(
            _job(entry_score=80.0), capped_cfg, regime="BULL"
        )
        self.assertAlmostEqual(chase_cap, 2.0)
        self.assertAlmostEqual(rr_cap, 1.3)

        with mock.patch("utils.trade_costs.roundtrip_cost_pct", return_value=0.3):
            passed = _eval(
                proposed_price=10130.0,
                best_bid=10120.0,
                best_ask=10130.0,
                vwap_price=10000.0,
                stop_price=9000.0,
                target_price=13000.0,
                entry_score=80.0,
                regime="BULL",
                now_ts=1_050.0,
            )
        # +1.3% 는 기본 1.2% 초과, 적응형 1.6% 이내
        self.assertEqual(passed.action, "AMEND_PRICE")

    def test_non_bull_or_low_score_keeps_base_limits(self) -> None:
        chase_s, vwap_s, rr_s = _effective_followup_limits(
            _job(entry_score=80.0), _CFG, regime="SIDEWAYS"
        )
        self.assertAlmostEqual(chase_s, 1.2)
        self.assertAlmostEqual(vwap_s, 2.5)
        self.assertAlmostEqual(rr_s, 1.3)
        chase_l, vwap_l, _ = _effective_followup_limits(
            _job(entry_score=65.0), _CFG, regime="BULL"
        )
        self.assertAlmostEqual(chase_l, 1.2)
        self.assertAlmostEqual(vwap_l, 2.5)

        held = _eval(
            proposed_price=10150.0,
            entry_score=65.0,
            regime="BULL",
            now_ts=1_050.0,
        )
        self.assertEqual(held.action, "HOLD_MAX_CHASE")


class RestAndFailSafeTest(unittest.TestCase):
    def test_hold_max_chase_rests_until_full_max_age(self) -> None:
        max_age = 300.0
        resting = _eval(
            proposed_price=10150.0,
            now_ts=1_000.0 + max_age * 0.85,
            cfg={**_CFG, "followup_rest_on_max_chase": True},
        )
        self.assertEqual(resting.action, "HOLD_MAX_CHASE")
        self.assertNotEqual(resting.action, "CANCEL_STALE")

        stale = _eval(
            proposed_price=10150.0,
            now_ts=1_000.0 + max_age * 1.05,
            cfg={**_CFG, "followup_rest_on_max_chase": True},
        )
        self.assertEqual(stale.action, "CANCEL_STALE")

    def test_transient_vwap_miss_passes_when_quote_and_vi_valid(self) -> None:
        with mock.patch("utils.trade_costs.roundtrip_cost_pct", return_value=0.3):
            r = _eval(vwap_price=None, vi_hard_blocked=False)
        self.assertNotEqual(r.action, "HOLD_DATA_MISSING")
        self.assertEqual(r.action, "AMEND_PRICE")

    def test_vi_block_never_overridden_or_cached(self) -> None:
        r = _eval(vi_hard_blocked=True, entry_score=90.0, regime="BULL")
        self.assertEqual(r.action, "CANCEL_SAFETY")

        clear_followup_snapshot_cache()
        missing = {
            "best_bid": None,
            "best_ask": None,
            "vwap_price": None,
            "vi_hard_blocked": True,
            "change_pct": None,
        }
        with mock.patch.object(bf, "_fetch_followup_market_once", return_value=dict(missing)), mock.patch.object(
            bf, "get_buy_followup_guards", return_value=dict(_CFG)
        ), mock.patch.object(bf.time, "sleep"):
            snap = bf._fetch_followup_market("h", "005930")
        self.assertIs(snap.get("vi_hard_blocked"), True)
        with bf._snapshot_lock:
            cached = bf._LAST_MARKET_SNAPSHOT.get("005930")
        if cached is not None:
            self.assertNotIn("vi_hard_blocked", cached[1])
            self.assertNotIn("vi", cached[1])


class SnapshotCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        clear_followup_snapshot_cache()
        reset_followup_session_stats()

    def test_snapshot_cache_backfills_within_ttl_and_expires(self) -> None:
        missing = {
            "best_bid": None,
            "best_ask": None,
            "vwap_price": None,
            "vi_hard_blocked": False,
            "change_pct": None,
        }
        with bf._snapshot_lock:
            bf._LAST_MARKET_SNAPSHOT["005930"] = (
                1_000.0,
                {"best_bid": 10040.0, "best_ask": 10050.0, "vwap": 9900.0},
            )
        with mock.patch.object(
            bf, "_fetch_followup_market_once", return_value=dict(missing)
        ), mock.patch.object(
            bf, "get_buy_followup_guards", return_value=dict(_CFG)
        ), mock.patch.object(bf.time, "sleep"), mock.patch.object(
            bf.time, "monotonic", return_value=1_020.0
        ):
            fresh = bf._fetch_followup_market("h", "005930")
        self.assertEqual(fresh.get("best_bid"), 10040.0)
        self.assertEqual(fresh.get("best_ask"), 10050.0)
        self.assertEqual(fresh.get("vwap_price"), 9900.0)
        self.assertEqual(fresh.get("snapshot_source"), "SNAPSHOT_CACHE_FALLBACK")
        self.assertIs(fresh.get("vi_hard_blocked"), False)

        with bf._snapshot_lock:
            bf._LAST_MARKET_SNAPSHOT["005930"] = (
                1_000.0,
                {"best_bid": 10040.0, "best_ask": 10050.0, "vwap": 9900.0},
            )
        with mock.patch.object(
            bf, "_fetch_followup_market_once", return_value=dict(missing)
        ), mock.patch.object(
            bf, "get_buy_followup_guards", return_value=dict(_CFG)
        ), mock.patch.object(bf.time, "sleep"), mock.patch.object(
            bf.time, "monotonic", return_value=1_060.0
        ):
            expired = bf._fetch_followup_market("h", "005930")
        self.assertIsNone(expired.get("best_bid"))
        self.assertIsNone(expired.get("vwap_price"))
        self.assertNotEqual(expired.get("snapshot_source"), "SNAPSHOT_CACHE_FALLBACK")

    def test_snapshot_retry_once_before_missing(self) -> None:
        bad = {
            "best_bid": None,
            "best_ask": None,
            "vwap_price": None,
            "vi_hard_blocked": False,
            "change_pct": None,
        }
        good = {
            "best_bid": 10040.0,
            "best_ask": 10050.0,
            "vwap_price": 9900.0,
            "vi_hard_blocked": False,
            "change_pct": 1.0,
        }
        calls = {"n": 0}

        def _once(host, stk_cd):
            calls["n"] += 1
            return dict(bad if calls["n"] == 1 else good)

        with mock.patch.object(bf, "_fetch_followup_market_once", side_effect=_once), mock.patch.object(
            bf, "get_buy_followup_guards", return_value=dict(_CFG)
        ), mock.patch.object(bf.time, "sleep") as slept:
            snap = bf._fetch_followup_market("h", "005930")
        self.assertEqual(calls["n"], 2)
        slept.assert_called()
        self.assertEqual(snap.get("best_bid"), 10040.0)
        self.assertEqual(snap.get("vwap_price"), 9900.0)


class AdaptiveSummaryTest(unittest.TestCase):
    def test_followup_adaptive_summary_emoji_free(self) -> None:
        stats = FollowupSessionStats(
            tracked=6,
            amended=3,
            cancelled_stale=1,
            held_chase=2,
            snapshot_retries=1,
            cache_fallbacks=1,
            cache_fallback_age_sec=18.0,
            vwap_skips=0,
            adaptive_n=1,
            adaptive_score=81.0,
            adaptive_chase_from=1.2,
            adaptive_chase_to=1.6,
            adaptive_vwap_from=2.5,
            adaptive_vwap_to=3.0,
        )
        text = format_followup_adaptive_summary(stats)
        self.assertIn("====================", text)
        self.assertIn("[1] 미체결 추격정정 적응형 가드 요약", text)
        self.assertIn("* 전체 추적: 6건", text)
        self.assertIn("- 적응형 완화:", text)
        self.assertIn("- 일시누락 복구:", text)
        self.assertIn("- 대기유지:", text)
        self.assertIn("> 요약:", text)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", text))


class RunJobRestTest(unittest.TestCase):
    def test_run_job_keeps_limit_when_rest_on_max_chase(self) -> None:
        job = _job(signal_ts=__import__("time").time())
        guards = {
            **_CFG,
            "max_chase_pct": 1.2,
            "max_spread_ticks": 3,
            "allow_market_fallback": True,
            "max_followup_steps": 1,
            "followup_rest_on_max_chase": True,
        }
        with mock.patch(
            "trading.buy_followup.get_buy_time_settings", return_value=(1, "market")
        ), mock.patch(
            "trading.buy_followup.get_buy_followup_guards", return_value=guards
        ), mock.patch(
            "trading.buy_followup.time.sleep"
        ), mock.patch(
            "trading.buy_followup._is_still_pending",
            return_value=(True, 5, {"ord_pric": "10000", "stex_tp": "1"}),
        ), mock.patch(
            "utils.order_session.current_session",
            return_value=SimpleNamespace(continuous=True),
        ), mock.patch.object(
            bf, "_current_price", return_value=10200
        ), mock.patch.object(
            bf, "_followup_regime", return_value="BULL"
        ), mock.patch.object(
            bf, "_cancel", return_value=True
        ) as cancel, mock.patch.object(
            bf, "_notify"
        ):
            bf._run_job(job)
        cancel.assert_not_called()


if __name__ == "__main__":
    unittest.main()
