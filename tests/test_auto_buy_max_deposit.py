"""auto buy 무인자·스케줄 최대 예수금.  python -m unittest tests.test_auto_buy_max_deposit"""

from __future__ import annotations

import unittest
from unittest import mock


class AutoBuyMaxDepositCmdTest(unittest.TestCase):
    def _patch_buy(self, deposit: int = 55_000_000):
        from telegram.commands import auto_cmd

        return mock.patch.multiple(
            auto_cmd,
            market_closed_reason=mock.Mock(return_value=None),
            available_deposit=mock.Mock(return_value=deposit),
            start_locked=mock.Mock(return_value=None),
            warmup_status=mock.Mock(return_value={"active": False}),
            get_auto_buy_settings=mock.Mock(
                return_value={"cond_seq": "0", "min_score": 60, "max_stocks": 5, "panic_mode": "block"}
            ),
        ), mock.patch.object(auto_cmd.session, "get_host_url", return_value="http://x"), mock.patch.object(
            auto_cmd.session, "get_token", return_value="tok"
        )

    def test_bare_auto_buy_uses_deposit_and_cond_01234(self) -> None:
        from telegram.commands import auto_cmd

        p1, p2, p3 = self._patch_buy()
        with p1, p2, p3:
            out = auto_cmd.handle_auto("auto buy")
            locked = auto_cmd.start_locked
        self.assertIn("Auto Buy 시작", out)
        self.assertIn("조건 0,1,2,3,4", out)
        self.assertIn("최대예수금 모드", out)
        self.assertIn("최대 예수금", out)
        self.assertIn("55,000,000", out)
        locked.assert_called_once()
        job = locked.call_args[0][1]
        with mock.patch.object(auto_cmd, "run_auto_buy") as run, \
                mock.patch.object(auto_cmd, "format_report", return_value="ok"), \
                mock.patch.object(auto_cmd, "offer_pending"), \
                mock.patch.object(auto_cmd, "send_message"):
            run.return_value = mock.Mock(panic_pending=None)
            job()
        self.assertEqual(run.call_args[0][1], 55_000_000)
        self.assertEqual(run.call_args[0][2], "0,1,2,3,4")
        self.assertIs(run.call_args.kwargs.get("progress"), auto_cmd._log_progress)

    def test_auto_alone_and_nbsp_and_autobuy_aliases(self) -> None:
        from telegram.commands import auto_cmd

        for cmd in ("auto", "auto\u00a0buy", "autobuy", "/auto buy"):
            p1, p2, p3 = self._patch_buy(12_000_000)
            with p1, p2, p3:
                out = auto_cmd.handle_auto(cmd)
            self.assertIn("Auto Buy 시작", out, msg=cmd)
            self.assertNotIn("사용법", out, msg=cmd)

    def test_explicit_amount_still_works(self) -> None:
        from telegram.commands import auto_cmd

        with mock.patch.object(auto_cmd.session, "get_host_url", return_value="http://x"), \
                mock.patch.object(auto_cmd.session, "get_token", return_value="tok"), \
                mock.patch.object(auto_cmd, "market_closed_reason", return_value=None), \
                mock.patch.object(
                    auto_cmd, "fit_budget_to_deposit", return_value=(1_000_000, 80_000_000)
                ) as fit, \
                mock.patch.object(auto_cmd, "start_locked", return_value=None), \
                mock.patch.object(auto_cmd, "warmup_status", return_value={"active": False}), \
                mock.patch.object(auto_cmd, "get_auto_buy_settings", return_value={
                    "cond_seq": "0", "min_score": 60, "max_stocks": 5, "panic_mode": "block",
                }):
            out = auto_cmd.handle_auto("auto buy 1000000 0")
        self.assertIn("예산 1,000,000원", out)
        fit.assert_called_once()
        self.assertEqual(fit.call_args[0][:2], ("http://x", 1_000_000))


class ScheduleMaxDepositTest(unittest.TestCase):
    def test_run_auto_buy_resolves_deposit_when_budget_zero(self) -> None:
        from telegram import exit_scheduler as es

        with mock.patch.object(es, "_logged_in_host", return_value="http://x"), \
                mock.patch("utils.market_hours.is_market_open", return_value=True), \
                mock.patch.object(es, "get_auto_buy_schedule", return_value={
                    "budget": 0, "cond_seq": "0,1,2,3,4", "news": False,
                }), \
                mock.patch("trading.auto_buy.available_deposit", return_value=42_000_000), \
                mock.patch.object(es, "send_message") as send, \
                mock.patch("telegram.commands.auto_cmd.handle_auto", return_value="") as handle:
            es._run_auto_buy("09:15")
        handle.assert_called_once()
        cmd = handle.call_args[0][0]
        self.assertIn("auto buy 42000000", cmd)
        self.assertIn("0 1 2 3 4", cmd)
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

    def test_legacy_hourly_15_migrates_to_30min(self) -> None:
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
            # 구 기본(매시 :15)을 settings 에만 남겨 승격 확인
            raw["auto_buy_schedule"]["schedule"] = list(st._LEGACY_AUTO_BUY_SCHEDULE)
            settings.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            with mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings):
                cfg = st.get_auto_buy_schedule()
            self.assertEqual(cfg["schedule"], list(st._DEFAULT_AUTO_BUY_SCHEDULE_30M))
            saved = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(
                saved["auto_buy_schedule"]["schedule"],
                list(st._DEFAULT_AUTO_BUY_SCHEDULE_30M),
            )

    def test_legacy_cond_seq_migrates_to_01234(self) -> None:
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
            raw["auto_buy"]["cond_seq"] = "0,1,2"
            raw["auto_buy_schedule"]["cond_seq"] = "0 1 2"
            settings.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            with mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings):
                self.assertEqual(st.get_auto_buy_settings()["cond_seq"], "0,1,2,3,4")
                self.assertEqual(st.get_auto_buy_schedule()["cond_seq"], "0,1,2,3,4")
            saved = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(saved["auto_buy"]["cond_seq"], "0,1,2,3,4")
            self.assertEqual(saved["auto_buy_schedule"]["cond_seq"], "0,1,2,3,4")

    def test_watch_real_skips_hantu_sync_dry_run_tg(self) -> None:
        """정기 한투 점검은 KIS watch real만 — check_drift dry-run TG 없음."""
        from telegram import exit_scheduler as es
        import inspect

        src = inspect.getsource(es._run_watch_real)
        self.assertNotIn("check_drift", src)
        self.assertNotIn("format_diff_report", src)

        with mock.patch("kis.kis_session.is_logged_in", return_value=True), \
                mock.patch("utils.market_hours.is_market_open", return_value=True), \
                mock.patch("telegram.commands.kis_watch_real_cmd.handle_kis_watch_real", return_value="ok") as kis, \
                mock.patch.object(es, "send_message") as send, \
                mock.patch("kis.kis_external_sync.check_drift") as drift:
            es._run_watch_real("한투", "10:00", "anal")
        kis.assert_called_once_with("anal 한투")
        drift.assert_not_called()
        self.assertTrue(any("KIS" in str(c) for c in send.call_args_list))


if __name__ == "__main__":
    unittest.main()
