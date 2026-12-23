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

    def test_addon_fill_does_not_count_toward_early_cap(self) -> None:
        today = datetime.now().strftime("%Y%m%d")
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "entry_guard_state.json"
            csv_path = Path(tmp) / f"{today}_paper.csv"
            state.write_text(
                json.dumps({"date": today, "codes": ["207940", "003090", "036460", "000001", "000002"]}),
                encoding="utf-8",
            )
            csv_path.write_text(
                "체결시간,종목명,매수매도,가격,수량,전략,남은주식수량,종목코드\n"
                "2026-12-23 09:40:00,대웅,매수,17484,10,auto_buy,133,003090\n"
                "2026-12-23 09:41:00,한국가스공사,매수,36856,10,auto_buy,103,036460\n"
                "2026-12-23 09:42:00,삼성바이오로직스,매수,1415000,1,auto_buy,1,207940\n",
                encoding="utf-8",
            )
            with mock.patch.object(eg, "_STATE_FILE", state), mock.patch(
                "utils.trade_log_paths.log_csv_path", return_value=csv_path
            ), mock.patch("trading.entry_guard._entry_scope", return_value="kiwoom:paper"):
                codes = eg.entries_today(datetime.now())
            self.assertEqual(codes, ["207940", "000001", "000002"])
            cfg = {"early_until": "10:30", "early_max_entries": 5}
            check = eg.check_early(codes, "285130", datetime(2026, 12, 23, 10, 0), cfg)
            self.assertTrue(check.ok)
            self.assertIn("3/5", check.detail)

    def test_addon_order_is_not_recorded(self) -> None:
        today = datetime.now().strftime("%Y%m%d")
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "entry_guard_state.json"
            with mock.patch.object(eg, "_STATE_FILE", state), mock.patch(
                "trading.entry_guard._entry_scope", return_value="kiwoom:paper"
            ):
                eg.record_entry("003090", new_entry=False)
                eg.record_entry("A207940", new_entry=True)
                eg.record_entry("207940", new_entry=True)
                self.assertEqual(eg.entries_today(datetime.now()), ["207940"])
                eg.release_entry("207940")
                self.assertEqual(eg.entries_today(datetime.now()), [])
            saved = json.loads(state.read_text(encoding="utf-8"))
            self.assertEqual(saved["date"], today)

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
