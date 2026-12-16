"""통합 스케줄 명령 (sched) · rsv time · login_renewal Hot-Reload.  python -m unittest tests.test_schedule_cmd"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telegram.commands.rsv import handle_rsv_time
from telegram.commands.sched_cmd import handle_sched
from utils import settings as st
from utils.reservations import add_reservation, load_reservations


class _IsolatedSchedules(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        src_default = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
        self.default = root / "settings-default.json"
        self.settings = root / "settings.json"
        shutil.copy(src_default, self.default)
        self._patch = mock.patch.multiple(
            st,
            DEFAULT_FILE=self.default,
            SETTINGS_FILE=self.settings,
        )
        self._patch.start()
        st.bootstrap_json(self.settings, json.loads(self.default.read_text(encoding="utf-8")))
        self.reservations = root / "reservations.json"
        import utils.reservations as rsv_mod

        self._rsv_patch = mock.patch.object(rsv_mod, "RESERVATIONS_FILE", self.reservations)
        self._rsv_patch.start()

    def tearDown(self) -> None:
        self._rsv_patch.stop()
        self._patch.stop()
        self._tmp.cleanup()

    def _snap(self) -> bytes:
        return self.settings.read_bytes()


class ScheduleValidationTest(_IsolatedSchedules):
    def test_reject_invalid_time(self) -> None:
        snap = self._snap()
        for bad in ("25:00", "09:60", "abc", ""):
            out = handle_sched(["set", "renewal", bad])
            self.assertNotIn("변경 완료", out)
            self.assertEqual(self._snap(), snap)

    def test_normalize_single_time(self) -> None:
        out = handle_sched(["set", "renewal", "9:5"])
        self.assertIn("08:55 -> 09:05", out)  # wait, before is 08:55 from default
        self.assertIn("09:05", out)
        self.assertEqual(st.get_login_renewal()["time"], "09:05")


class ScheduleMutationsTest(_IsolatedSchedules):
    def test_single_targets_persist(self) -> None:
        handle_sched(["set", "pick", "20:30"])
        handle_sched(["set", "morning", "09:15"])
        handle_sched(["set", "briefing", "08:30"])
        handle_sched(["set", "gitsync", "23:30"])
        handle_sched(["set", "perf", "16:20"])
        pick = st.get_nextday_pick()
        self.assertEqual(pick["time"], "20:30")
        self.assertTrue(pick["enabled"])
        self.assertEqual(pick["morning_time"], "09:15")
        self.assertEqual(st.get_daily_briefing()["time"], "08:30")
        self.assertEqual(st.get_git_sync_time(), "23:30")
        self.assertEqual(st.get_recm_perf_time(), "16:20")

    def test_sell_set_add_del(self) -> None:
        handle_sched(["set", "sell", "09:20,11:00,14:00,14:55"])
        sched = st.get_auto_sell_settings()["schedule"]
        self.assertEqual(sched, ["09:20", "11:00", "14:00", "14:55"])
        out = handle_sched(["add", "sell", "11:00"])
        self.assertIn("이미 등록", out)
        handle_sched(["add", "sell", "12:00"])
        self.assertIn("12:00", st.get_auto_sell_settings()["schedule"])
        handle_sched(["del", "sell", "09:20"])
        self.assertNotIn("09:20", st.get_auto_sell_settings()["schedule"])

    def test_buy_schedule_default_and_toggle(self) -> None:
        cfg = st.get_auto_buy_schedule()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["budget"], 100_000_000)
        self.assertEqual(cfg["cond_seq"], "0,1,2")
        self.assertIn("08:15", cfg["schedule"])
        self.assertIn("15:15", cfg["schedule"])
        handle_sched(["off", "buy"])
        self.assertFalse(st.get_auto_buy_schedule()["enabled"])
        handle_sched(["on", "buy"])
        self.assertTrue(st.get_auto_buy_schedule()["enabled"])
        handle_sched(["del", "buy", "08:15"])
        self.assertNotIn("08:15", st.get_auto_buy_schedule()["schedule"])
        handle_sched(["add", "buy", "08:15"])
        self.assertIn("08:15", st.get_auto_buy_schedule()["schedule"])
        text = handle_sched(["list"])
        self.assertIn("정기 Auto Buy (buy)", text)

    def test_legacy_30m_budget_migrates_to_100m(self) -> None:
        raw = json.loads(self.settings.read_text(encoding="utf-8"))
        raw["auto_buy_schedule"]["budget"] = 30_000_000
        self.settings.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        cfg = st.get_auto_buy_schedule()
        self.assertEqual(cfg["budget"], 100_000_000)
        saved = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(saved["auto_buy_schedule"]["budget"], 100_000_000)
        # 의도적 다른 금액은 유지
        raw = json.loads(self.settings.read_text(encoding="utf-8"))
        raw["auto_buy_schedule"]["budget"] = 50_000_000
        self.settings.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        self.assertEqual(st.get_auto_buy_schedule()["budget"], 50_000_000)

    def test_real_account_set_and_new(self) -> None:
        handle_sched(["set", "real.한투", "09:30,13:30"])
        acc = st.get_watch_real_schedule_full()["accounts"]["한투"]
        self.assertEqual(acc, ["09:30", "13:30"])
        handle_sched(["set", "real.미래", "10:00"])
        self.assertEqual(st.get_watch_real_schedule_full()["accounts"]["미래"], ["10:00"])

    def test_on_off_and_perf_empty(self) -> None:
        handle_sched(["off", "perf"])
        self.assertEqual(st.get_recm_perf_time(), "")
        handle_sched(["on", "perf"])
        self.assertEqual(st.get_recm_perf_time(), "16:10")
        handle_sched(["off", "sell"])
        self.assertFalse(st.get_auto_sell_settings()["enabled"])


class ScheduleResetTest(_IsolatedSchedules):
    def test_partial_and_full_reset(self) -> None:
        handle_sched(["set", "renewal", "07:00"])
        handle_sched(["reset", "renewal"])
        self.assertEqual(st.get_login_renewal()["time"], "08:55")
        handle_sched(["set", "pick", "22:00"])
        handle_sched(["reset"])
        self.assertEqual(st.get_nextday_pick()["time"], "21:00")


class RsvTimeTest(_IsolatedSchedules):
    def test_rsv_time_updates_file(self) -> None:
        rid, _, _ = add_reservation("10:00", "report")
        out = handle_rsv_time(str(rid), "10:30")
        self.assertIn("10:00 -> 10:30", out)
        items = load_reservations()["items"]
        self.assertEqual(items[0]["time"], "10:30")


class LoginRenewalWakeTest(_IsolatedSchedules):
    def test_set_renewal_persists_and_wake(self) -> None:
        from telegram import login_renewal

        with mock.patch.object(login_renewal, "wake_scheduler") as wake:
            self.assertTrue(login_renewal.set_renewal_time("08:40"))
            wake.assert_called_once()
        self.assertEqual(st.get_login_renewal()["time"], "08:40")


if __name__ == "__main__":
    unittest.main()