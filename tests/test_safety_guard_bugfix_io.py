"""safety_guard 성공 코드, 손상 시각, 워밍업 지연, 단일 저장."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading import safety_guard as sg

CFG = {
    "enabled": True,
    "daily_loss_pct": 3.0,
    "loss_streak": 3,
    "loss_streak_pause_min": 120,
    "warmup_trades": 2,
    "warmup_scale": 0.5,
    "index_drop_pct": -2.0,
    "index_drop_any_pct": -3.0,
    "stock_surge_pct": 15.0,
    "upper_limit_pct": 97.0,
    "vi_cooldown_min": 10,
    "max_daily_buys": 20,
    "max_daily_buy_pct": 50.0,
}
NOW = datetime(2026, 10, 19, 14, 0, 0)


class SafetyGuardBugfixTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state.json"
        self.patches = [
            mock.patch.object(sg, "_STATE_FILE", self.state),
            mock.patch.object(sg, "_emit", lambda *a, **k: None),
            mock.patch.object(sg, "get_safety_guard", return_value=dict(CFG)),
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_lookup.lookup_stock_meta", return_value={"market": "0"}),
            mock.patch.object(
                sg, "check_portfolio_risk", return_value=sg.SafetyCheck("portfolio_risk", "포트폴리오 리스크", True, "ok")
            ),
            mock.patch("api.ka10054.fetch_vi_events", return_value=[]),
            mock.patch(
                "api.ka10001.fn_ka10001",
                return_value={"return_code": 0, "cur_prc": "+10000", "flu_rt": "+1.00", "upl_pric": "+13000"},
            ),
            mock.patch("trading.portfolio_manager.get_portfolio", return_value=SimpleNamespace(total_assets=10_000_000, day_pnl=0)),
            mock.patch(
                "trading.market_analyzer.get_market_status",
                return_value={"0": SimpleNamespace(kr_name="코스피", change_pct=0.0)},
            ),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self) -> None:
        for patch in reversed(self.patches):
            patch.stop()
        self.tmp.cleanup()

    def test_guarded_buy_counts_only_explicit_success(self) -> None:
        cases = [
            ({"return_code": 0}, 1),
            ({"return_code": "0"}, 1),
            ({"return_code": None}, 0),
            ({}, 0),
            ({"return_code": 1}, 0),
            (None, 0),
        ]
        for result, expected in cases:
            with self.subTest(result=result):
                if self.state.exists():
                    self.state.unlink()
                with mock.patch("api.kt10000.fn_kt10000", return_value=result), mock.patch.object(
                    sg, "record_buy_order"
                ) as recorded:
                    sg.guarded_buy("host", "005930", 1, 10_000, source="test")
                self.assertEqual(recorded.call_count, expected)

    def test_corrupt_loss_timestamp_does_not_raise(self) -> None:
        results = [{"code": "005930", "loss": True, "at": "not-a-date"} for _ in range(3)]
        check, resume = sg.check_loss_streak(results, "", NOW, CFG)
        self.assertTrue(check.ok)
        self.assertFalse(resume)
        self.assertIn("손상", check.detail)

    def _seed_expired_streak(self) -> None:
        old = (NOW - timedelta(minutes=180)).isoformat(timespec="seconds")
        sg._save_state(
            {
                "day": NOW.strftime("%Y%m%d"),
                "buys": 0,
                "buy_amount": 0,
                "alerts": [],
                "streak_reset_at": "",
                "warmup_remaining": 0,
                "warmup_reason": "",
                "results": [{"code": "005930", "loss": True, "at": old} for _ in range(3)],
            }
        )

    def test_warmup_waits_until_other_checks_pass(self) -> None:
        self._seed_expired_streak()
        with mock.patch(
            "trading.portfolio_manager.get_portfolio",
            return_value=SimpleNamespace(total_assets=10_000_000, day_pnl=-500_000),
        ), mock.patch.object(sg, "start_warmup") as warmup:
            verdict = sg.check_safety_guard("host", "005930", 1, 10_000, source="test", now=NOW)
        self.assertTrue(verdict.blocked)
        warmup.assert_not_called()

        self._seed_expired_streak()
        with mock.patch.object(sg, "start_warmup", wraps=sg.start_warmup) as warmup:
            verdict = sg.check_safety_guard("host", "005930", 1, 10_000, source="test", now=NOW)
        self.assertFalse(verdict.blocked)
        warmup.assert_called_once()

    def test_record_paths_load_and_save_once(self) -> None:
        loads = {"n": 0}
        saves = {"n": 0}
        real_load = sg._load_state
        real_save = sg._save_state

        def load(now):
            loads["n"] += 1
            return real_load(now)

        def save(data):
            saves["n"] += 1
            return real_save(data)

        with mock.patch.object(sg, "_load_state", side_effect=load), mock.patch.object(sg, "_save_state", side_effect=save):
            sg.record_buy_order("005930", 10_000, now=NOW)
        self.assertEqual((loads["n"], saves["n"]), (1, 1))

        loads["n"] = saves["n"] = 0
        with mock.patch.object(sg, "_load_state", side_effect=load), mock.patch.object(sg, "_save_state", side_effect=save):
            sg.record_trade_result("005930", loss=False, now=NOW)
        self.assertEqual((loads["n"], saves["n"]), (1, 1))

    def test_save_leaves_no_temp_file(self) -> None:
        sg.record_buy_order("005930", 1_000, now=NOW)
        leftovers = list(Path(self.tmp.name).glob("*.tmp")) + list(Path(self.tmp.name).glob(".safety_state_*"))
        self.assertEqual(leftovers, [])
        self.assertTrue(self.state.exists())


if __name__ == "__main__":
    unittest.main()
