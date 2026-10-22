"""G: 드라이브(Google Drive) 연결이 잠깐 끊길 때 — 설정은 마지막 정상 값으로 계속, 파일을 기본값으로 덮어쓰지 않음,
감시 스레드는 오류가 나도 죽지 않음.  python -m unittest tests.test_drive_outage"""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from utils import file_io


class _DataDirMixin:
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def drive_lost(self):
        """폴더째 사라짐 = 드라이브 연결 끊김 (WinError 3)."""
        gone = self.root / "gone"
        self.data.rename(gone)
        return gone

    def drive_back(self, gone: Path) -> None:
        gone.rename(self.data)


class FileIoOutageTest(_DataDirMixin, unittest.TestCase):
    def test_last_good_value_when_folder_missing(self) -> None:
        path = self.data / "a.json"
        file_io.save_json(path, {"v": 1})
        self.assertEqual(file_io.load_json(path, {"v": 0}), {"v": 1})
        gone = self.drive_lost()
        with self.assertLogs("ai_stock.file_io", level="WARNING"):
            self.assertEqual(file_io.load_json(path, {"v": 0}), {"v": 1})
        self.drive_back(gone)
        path.write_text('{"v": 2}', encoding="utf-8")
        self.assertEqual(file_io.load_json(path), {"v": 2})

    def test_missing_file_in_existing_folder_is_really_missing(self) -> None:
        path = self.data / "b.json"
        file_io.save_json(path, {"v": 1})
        file_io.load_json(path)
        path.unlink()
        self.assertEqual(file_io.load_json(path, {"v": 0}), {"v": 0})

    def test_bootstrap_only_when_folder_exists_and_file_absent(self) -> None:
        path = self.data / "c.json"
        self.assertTrue(file_io.bootstrap_json(path, {"items": []}))
        file_io.save_json(path, {"items": [1]})
        self.assertFalse(file_io.bootstrap_json(path, {"items": []}))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"items": [1]})
        gone = self.drive_lost()
        self.assertFalse(file_io.bootstrap_json(path, {"items": []}))
        self.assertFalse(self.data.exists())  # 폴더를 새로 만들지도 않는다
        self.drive_back(gone)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"items": [1]})

    def test_repeated_failures_log_once_per_interval(self) -> None:
        path = self.data / "d.json"
        file_io.save_json(path, {"v": 1})
        file_io.load_json(path)
        gone = self.drive_lost()
        with self.assertLogs("ai_stock.file_io", level="WARNING") as logs:
            for _ in range(20):
                file_io.load_json(path)
        self.assertEqual(len(logs.output), 1)
        self.drive_back(gone)
        lost = FileNotFoundError(3, "지정된 경로를 찾을 수 없습니다", "G:\\")
        with mock.patch.object(file_io.os, "replace", side_effect=lost), \
                self.assertLogs("ai_stock.file_io", level="ERROR") as logs:
            for _ in range(20):
                self.assertFalse(file_io.save_json(path, {"v": 2}))
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(file_io.load_json(path), {"v": 1})


class SettingsOutageTest(_DataDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        from utils import settings

        self.settings = settings
        (self.data / "settings-default.json").write_text(
            json.dumps({"market_hours": {"start": "09:00", "end": "15:30"}, "max_holdings": 0}), encoding="utf-8")
        (self.data / "settings.json").write_text(
            json.dumps({"market_hours": {"start": "08:00", "end": "20:00"}, "max_holdings": 5}), encoding="utf-8")
        self._patches = [
            mock.patch.object(settings, "SETTINGS_DIR", self.data),
            mock.patch.object(settings, "SETTINGS_FILE", self.data / "settings.json"),
            mock.patch.object(settings, "DEFAULT_FILE", self.data / "settings-default.json"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        super().tearDown()

    def test_user_settings_kept_and_nothing_written_during_outage(self) -> None:
        self.assertEqual(self.settings.get_market_hours(), ("08:00", "20:00"))
        before = (self.data / "settings.json").read_text(encoding="utf-8")
        gone = self.drive_lost()
        with self.assertLogs("ai_stock.file_io", level="WARNING"):
            for _ in range(5):
                self.assertEqual(self.settings.get_market_hours(), ("08:00", "20:00"))
                self.assertEqual(self.settings.get_max_holdings(), 5)
        self.assertFalse(self.data.exists())
        self.drive_back(gone)
        self.assertEqual((self.data / "settings.json").read_text(encoding="utf-8"), before)

    def test_market_hours_never_raise_even_without_any_cache(self) -> None:
        self.drive_lost()
        with mock.patch.object(file_io, "_last_good", {}), self.assertLogs("ai_stock.file_io", level="WARNING"):
            self.assertEqual(self.settings.get_market_hours(), ("09:00", "15:30"))


class WatchThreadSurvivesTest(unittest.TestCase):
    def test_holdings_watch_loop_continues_after_error(self) -> None:
        from trading import holdings_watch as hw

        calls = []

        def flaky_open():
            calls.append(1)
            if len(calls) == 1:
                raise KeyError("market_hours")
            hw._stop_event.set()
            return False

        stop = threading.Event()
        with mock.patch.object(hw, "is_market_open", side_effect=flaky_open), \
                mock.patch.object(hw, "_stop_event", stop), \
                mock.patch.object(hw, "POLL_INTERVAL_SEC", 0), mock.patch.object(hw, "_OFF_MARKET_SLEEP_SEC", 0):
            hw._loop()
        self.assertEqual(len(calls), 2)

    def test_reservation_failure_does_not_stop_others(self) -> None:
        from datetime import datetime

        from telegram import reservation_scheduler as rs

        items = [{"id": 1, "time": "09:00", "command": "a", "once": False},
                 {"id": 2, "time": "09:00", "command": "b", "once": False}]
        ran = []

        def execute(r):
            ran.append(r["id"])
            if r["id"] == 1:
                raise RuntimeError("boom")

        with mock.patch.object(rs, "list_reservations", return_value=items), \
                mock.patch.object(rs, "_execute_reservation", side_effect=execute), \
                mock.patch.object(rs, "_executed_today", {}):
            rs._run_due(datetime(2026, 10, 22, 9, 0, 5))
        self.assertEqual(ran, [1, 2])


if __name__ == "__main__":
    unittest.main()
