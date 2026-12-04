"""WR12 실행창 · WR13 테이프 · WR14 세션/영업일."""

from __future__ import annotations

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from trading.external_account import Holding, holding_days
from trading.external_exit_pending import (
    seed_soft_exits_from_actions,
    soft_exit_urgency_tier,
    SoftExitItem,
)
from trading.position_action import (
    FULL_STOP,
    MISSED_STOP_EXIT,
    PARTIAL_TAKE,
    REBOUND_EXIT,
    REDUCE,
    STAGNANT_EXIT,
)
from trading.watch_real_rules import (
    floor_confirm_ready,
    near_close_urgency_boost,
    rebound_in_window,
    session_phase,
    soft_exit_allowed_by_session,
    soft_exit_in_exec_window,
    tape_confirm_ok,
)


def _row(kind: str, *, code="005930", price=70000, ret=-2.0, change_pct=-1.5, rebound=0, floor=0):
    holding = Holding(code, "삼성전자", 10, 70000.0, "2026-11-01")
    pos = SimpleNamespace(
        holding=holding,
        price=price,
        return_pct=ret,
        change_pct=change_pct,
        minutes=None,
        ok=True,
    )
    action = SimpleNamespace(kind=kind, label=kind, reason=f"reason-{kind}")
    return SimpleNamespace(position=pos, action=action, missed_guide=None)


def _analysis(rows, account="테스트"):
    return SimpleNamespace(rows=rows, portfolio=SimpleNamespace(account=account))


class TestWR12ExecWindow(unittest.TestCase):
    def test_rebound_approach_band(self) -> None:
        with patch("trading.watch_real_rules._pos_cfg", return_value={
            "exec_window_enabled": True,
            "rebound_approach_pct": 1.5,
        }):
            self.assertTrue(rebound_in_window(98500, 100000))  # -1.5%
            self.assertFalse(rebound_in_window(98000, 100000))  # -2%

    def test_floor_confirm_ready(self) -> None:
        started = datetime(2026, 12, 3, 10, 0, 0)
        now = datetime(2026, 12, 3, 10, 1, 0)
        self.assertTrue(floor_confirm_ready(started.isoformat(), now=now, confirm_sec=60))
        self.assertFalse(floor_confirm_ready(started.isoformat(), now=now, confirm_sec=120))

    def test_soft_exit_rebound_suppress_far(self) -> None:
        from datetime import datetime, timedelta

        row = {
            "rebound": 100000,
            "rebound_hit": False,
            "near_rebound_since": (datetime.now() - timedelta(seconds=60)).isoformat(),
        }
        with patch("trading.watch_real_rules._pos_cfg", return_value={
            "exec_window_enabled": True,
            "rebound_approach_pct": 1.5,
            "pulse_rebound_dwell": True,
            "rebound_approach_confirm_sec": 30,
        }):
            self.assertFalse(soft_exit_in_exec_window(REBOUND_EXIT, price=90000, state_row=row))
            self.assertTrue(soft_exit_in_exec_window(REBOUND_EXIT, price=99000, state_row=row))

    def test_upsert_preserves_flags(self) -> None:
        from trading import external_watch_state as ews

        account = "_wr12_test_"
        # seed state with flags
        with ews._lock:
            data = ews._load()
            data.setdefault("accounts", {})[account] = {
                "updated_at": "2026-12-03T10:00:00",
                "items": {
                    "005930": {
                        "name": "삼성전자",
                        "rebound_hit": True,
                        "below_floor": True,
                        "below_floor_since": "2026-12-03T09:50:00",
                        "near_rebound_since": "2026-12-03T09:55:00",
                        "partial_stage": 1,
                        "peak_pnl_pct": 12.0,
                    }
                },
            }
            ews._save(data)

        guide = SimpleNamespace(final_floor_price=60000, rebound_target_price=80000)
        pos = SimpleNamespace(
            holding=Holding("005930", "삼성전자", 10, 70000.0),
            price=70000,
            return_pct=5.0,
            ok=True,
        )
        analysis = SimpleNamespace(
            portfolio=SimpleNamespace(account=account),
            rows=[
                SimpleNamespace(
                    position=pos,
                    action=SimpleNamespace(kind="hold", label="보유"),
                    weight_pct=10.0,
                    total_score=70,
                    missed_guide=guide,
                )
            ],
        )
        ews.upsert_from_analysis(analysis)
        row = ews.get_account_state(account)["005930"]
        self.assertTrue(row["rebound_hit"])
        self.assertTrue(row["below_floor"])
        self.assertEqual(row["below_floor_since"], "2026-12-03T09:50:00")
        self.assertEqual(row["partial_stage"], 1)


class TestWR13Tape(unittest.TestCase):
    def test_critical_always_ok(self) -> None:
        ok, _ = tape_confirm_ok(FULL_STOP, change_pct=None, volume_ratio=None)
        self.assertTrue(ok)

    def test_mid_tier_needs_tape(self) -> None:
        with patch("utils.settings.get_portfolio_advisor", return_value={
            "soft_exit_tape_confirm": True,
            "soft_exit_volume_burst_ratio": 1.2,
            "soft_exit_min_change_pct": 0.8,
            "soft_exit_tape_fail_open": False,
        }), patch("utils.settings.get_entry_guard", return_value={"volume_burst_ratio": 1.2}):
            ok_bad, _ = tape_confirm_ok(REDUCE, change_pct=-0.1, volume_ratio=0.5)
            self.assertFalse(ok_bad)
            ok_chg, note = tape_confirm_ok(REDUCE, change_pct=-1.2, volume_ratio=0.5)
            self.assertTrue(ok_chg)
            self.assertIn("등락", note)

    def test_seed_skips_dead_tape_reduce(self) -> None:
        rows = [_row(REDUCE, change_pct=0.0)]
        with patch("trading.external_watch_state.is_soft_exit_suppressed", return_value=False), patch(
            "trading.external_watch_state.get_account_state", return_value={}
        ), patch("trading.watch_real_rules.session_phase", return_value="active"), patch(
            "utils.settings.get_portfolio_advisor",
            return_value={
                "soft_exit_suppress_hours": 0,
                "soft_exit_ack_state": False,
                "soft_exit_tape_confirm": True,
                "soft_exit_volume_burst_ratio": 1.2,
                "soft_exit_min_change_pct": 0.8,
                "soft_exit_tape_fail_open": False,
            },
        ), patch("utils.settings.get_entry_guard", return_value={"volume_burst_ratio": 1.2}), patch(
            "trading.watch_real_rules._pos_cfg",
            return_value={"exec_window_enabled": True, "exec_respect_open_guard": True},
        ):
            seeded = seed_soft_exits_from_actions(_analysis(rows))
            self.assertEqual(seeded, [])

    def test_seed_passes_adverse_tape(self) -> None:
        rows = [_row(STAGNANT_EXIT, change_pct=-1.5)]
        with patch("trading.external_watch_state.is_soft_exit_suppressed", return_value=False), patch(
            "trading.external_watch_state.get_account_state", return_value={}
        ), patch("trading.watch_real_rules.session_phase", return_value="active"), patch(
            "utils.settings.get_portfolio_advisor",
            return_value={
                "soft_exit_suppress_hours": 0,
                "soft_exit_ack_state": False,
                "soft_exit_tape_confirm": True,
                "soft_exit_volume_burst_ratio": 1.2,
                "soft_exit_min_change_pct": 0.8,
                "soft_exit_tape_fail_open": False,
            },
        ), patch("utils.settings.get_entry_guard", return_value={"volume_burst_ratio": 1.2}), patch(
            "trading.watch_real_rules._pos_cfg",
            return_value={"exec_window_enabled": True, "exec_respect_open_guard": True},
        ):
            seeded = seed_soft_exits_from_actions(_analysis(rows))
            self.assertEqual(len(seeded), 1)
            self.assertTrue("등락" in seeded[0].bullet or "테이프" in seeded[0].bullet)


class TestWR14Session(unittest.TestCase):
    def test_open_guard_limits_kinds(self) -> None:
        self.assertTrue(soft_exit_allowed_by_session(FULL_STOP, phase="open_guard"))
        self.assertTrue(soft_exit_allowed_by_session(MISSED_STOP_EXIT, phase="open_guard"))
        with patch("trading.watch_real_rules._pos_cfg", return_value={"exec_respect_open_guard": True}):
            self.assertFalse(soft_exit_allowed_by_session(PARTIAL_TAKE, phase="open_guard"))
            self.assertFalse(soft_exit_allowed_by_session(REBOUND_EXIT, phase="open_guard"))

    def test_near_close_urgency_boost(self) -> None:
        self.assertEqual(near_close_urgency_boost(2, phase="near_close"), 1)
        self.assertEqual(near_close_urgency_boost(0, phase="near_close"), 0)
        self.assertEqual(near_close_urgency_boost(2, phase="active"), 2)

    def test_urgency_uses_near_close(self) -> None:
        it = SoftExitItem("005930", "삼성", "[정체]", "x", -1.0, action_kind=STAGNANT_EXIT)
        with patch("trading.watch_real_rules.session_phase", return_value="near_close"):
            self.assertEqual(soft_exit_urgency_tier(it), 2)  # 3 → 2

    def test_holding_business_days(self) -> None:
        # 2026-11-27(금) → 2026-12-02(수): 캘린더 5, 영업일 3 (금·월·화)
        h = Holding("005930", "삼성전자", 1, 1.0, "2026-11-27")
        self.assertEqual(holding_days(h, today="2026-12-02", business_days=False), 5)
        self.assertEqual(holding_days(h, today="2026-12-02", business_days=True), 3)

    def test_session_phase_closed(self) -> None:
        with patch("utils.market_hours.is_market_open", return_value=False):
            self.assertEqual(session_phase(datetime(2026, 12, 3, 18, 0)), "closed")


if __name__ == "__main__":
    unittest.main()
