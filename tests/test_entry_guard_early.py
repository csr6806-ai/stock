"""장 초반 당일 진입 한도. python -m unittest tests.test_entry_guard_early"""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from trading import entry_guard as eg
from utils import settings as st


class EarlyEntryCapTest(unittest.TestCase):
    def test_before_1030_allows_five_and_blocks_sixth(self) -> None:
        cfg = {"early_until": "10:30", "early_max_entries": 5}
        now = datetime(2026, 12, 21, 10, 0)
        used = ["000001", "000002", "000003", "000004"]
        ok = eg.check_early(used, "000005", now, cfg)
        self.assertTrue(ok.ok)
        self.assertIn("4/5", ok.detail)
        blocked = eg.check_early(used + ["000005"], "000006", now, cfg)
        self.assertFalse(blocked.ok)
        self.assertTrue(blocked.severe)
        self.assertIn("5/5", blocked.detail)

    def test_after_1030_not_capped(self) -> None:
        cfg = {"early_until": "10:30", "early_max_entries": 5}
        now = datetime(2026, 12, 21, 10, 30)
        check = eg.check_early(["1", "2", "3", "4", "5"], "6", now, cfg)
        self.assertTrue(check.ok)

    def test_default_setting_is_five(self) -> None:
        self.assertEqual(st.get_entry_guard()["early_max_entries"], 5)

    def test_legacy_three_in_settings_promotes_to_five(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text(json.dumps({"entry_guard": {"early_max_entries": 3}}), encoding="utf-8")
            with mock.patch.object(st, "SETTINGS_FILE", path), mock.patch.object(
                st, "load_settings", side_effect=lambda: json.loads(path.read_text(encoding="utf-8"))
            ), mock.patch.object(
                st,
                "save_settings",
                side_effect=lambda data: path.write_text(json.dumps(data), encoding="utf-8"),
            ):
                self.assertEqual(st.get_entry_guard()["early_max_entries"], 5)
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(saved["entry_guard"]["early_max_entries"], 5)
