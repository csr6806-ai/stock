"""auto buy 무인자·스케줄 최대 예수금.  python -m unittest tests.test_auto_buy_max_deposit"""

from __future__ import annotations

import unittest
from unittest import mock


class AutoBuyMaxDepositCmdTest(unittest.TestCase):
    def test_bare_auto_buy_uses_deposit_and_cond_012(self) -> None:
        from telegram.commands import auto_cmd

        with mock.patch.object(auto_cmd.session, "get_host_url", return_value="http://x"), \
                mock.patch.object(auto_cmd.session, "get_token", return_value="tok"), \
                mock.patch.object(auto_cmd, "market_closed_reason", return_value=None), \
                mock.patch.object(auto_cmd, "available_deposit", return_value=55_000_000) as dep, \
                mock.patch.object(auto_cmd, "start_locked", return_value=None) as locked, \
                mock.patch.object(auto_cmd, "warmup_status", return_value={"active": False}), \
                mock.patch.object(auto_cmd, "get_auto_buy_settings", return_value={
                    "cond_seq": "0", "min_score": 60, "max_stocks": 5, "panic_mode": "block",
                }):
            out = auto_cmd.handle_auto("auto buy")
        self.assertIn("Auto Buy 시작", out)
        self.assertIn("조건 0,1,2", out)
        self.assertIn("최대 예수금", out)
        self.assertIn("55,000,000", out)
        dep.assert_called_once()
        locked.assert_called_once()
        job = locked.call_args[0][1]
        with mock.patch.object(auto_cmd, "run_auto_buy") as run, \
                mock.patch.object(auto_cmd, "format_report", return_value="ok"), \
                mock.patch.object(auto_cmd, "offer_pending"), \
                mock.patch.object(auto_cmd, "send_message"):
            run.return_value = mock.Mock(panic_pending=None)
            job()
        self.assertEqual(run.call_args[0][1], 55_000_000)
        self.assertEqual(run.call_args[0][2], "0,1,2")

    def test_explicit_amount_still_works(self) -> None:
        from telegram.commands import auto_cmd

        with mock.patch.object(auto_cmd.session, "get_host_url", return_value="http://x"), \
                mock.patch.object(auto_cmd.session, "get_token", return_value="tok"), \
                mock.patch.object(auto_cmd, "market_closed_reason", return_value=None), \
                mock.patch.object(auto_cmd, "check_deposit", return_value=80_000_000) as chk, \
                mock.patch.object(auto_cmd, "start_locked", return_value=None), \
                mock.patch.object(auto_cmd, "warmup_status", return_value={"active": False}), \
                mock.patch.object(auto_cmd, "get_auto_buy_settings", return_value={
                    "cond_seq": "0", "min_score": 60, "max_stocks": 5, "panic_mode": "block",
                }):
            out = auto_cmd.handle_auto("auto buy 1000000 0")
        self.assertIn("예산 1,000,000원", out)
        chk.assert_called_once_with("http://x", 1_000_000)


class ScheduleMaxDepositTest(unittest.TestCase):
    def test_run_auto_buy_resolves_deposit_when_budget_zero(self) -> None:
        from telegram import exit_scheduler as es

        with mock.patch.object(es, "_logged_in_host", return_value="http://x"), \
                mock.patch("utils.market_hours.is_market_open", return_value=True), \
                mock.patch.object(es, "get_auto_buy_schedule", return_value={
                    "budget": 0, "cond_seq": "0,1,2", "news": False,
                }), \
                mock.patch("trading.auto_buy.available_deposit", return_value=42_000_000), \
                mock.patch.object(es, "send_message") as send, \
                mock.patch("telegram.commands.auto_cmd.handle_auto", return_value="") as handle:
            es._run_auto_buy("09:15")
        handle.assert_called_once()
        cmd = handle.call_args[0][0]
        self.assertIn("auto buy 42000000", cmd)
        self.assertIn("0 1 2", cmd)
        self.assertTrue(any("최대 예수금 42,000,000원" in str(c) for c in send.call_args_list))

    def test_legacy_30m_migrates_to_zero(self) -> None:
        from utils import settings as st
        import json
        import tempfile
        from pathlib import Path
        import shutil

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
            default = root / "settings-default.json"
            settings = root / "settings.json"
            shutil.copy(src, default)
            raw = json.loads(default.read_text(encoding="utf-8"))
            raw["auto_buy_schedule"]["budget"] = 30_000_000
            settings.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            with mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings):
                cfg = st.get_auto_buy_schedule()
            self.assertEqual(cfg["budget"], 0)
            saved = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(saved["auto_buy_schedule"]["budget"], 0)


if __name__ == "__main__":
    unittest.main()
