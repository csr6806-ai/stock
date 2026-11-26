"""dev autoreload 명령·설정.  python -m unittest tests.test_dev_autoreload"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telegram.commands.autoreload_cmd import handle_autoreload
from utils import settings as st
from utils.dev_autoreload import _diff_paths


class AutoreloadSettingsTest(unittest.TestCase):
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

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def test_on_off_persists(self) -> None:
        with mock.patch.dict("os.environ", {"AISTOCK_SUPERVISED": "1"}):
            with mock.patch("utils.dev_autoreload.refresh_dev_autoreload"):
                out = handle_autoreload(["on"])
                self.assertIn("[ON]", out)
        self.assertTrue(st.get_dev_autoreload()["enabled"])
        with mock.patch("utils.dev_autoreload.refresh_dev_autoreload"):
            handle_autoreload(["off"])
        self.assertFalse(st.get_dev_autoreload()["enabled"])

    def test_on_rejected_without_supervisor(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            out = handle_autoreload(["on"])
            self.assertIn("감독", out)
            self.assertFalse(st.get_dev_autoreload()["enabled"])


class AutoreloadSnapshotTest(unittest.TestCase):
    def test_diff_detects_mtime(self) -> None:
        before = {"a.py": 1.0, "b.py": 2.0}
        after = {"a.py": 1.5, "b.py": 2.0}
        self.assertEqual(_diff_paths(before, after), ["a.py"])


if __name__ == "__main__":
    unittest.main()