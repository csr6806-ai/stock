"""dev autoreload — quiet debounce·구문 검사.  python -m unittest tests.test_dev_autoreload"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telegram.commands.autoreload_cmd import handle_autoreload
from utils import settings as st
from utils.dev_autoreload import _WatchState, _diff_paths, _tick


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

    def test_default_settle_and_syntax(self) -> None:
        cfg = st.get_dev_autoreload()
        self.assertGreaterEqual(cfg["settle_sec"], 8)
        self.assertTrue(cfg["syntax_check"])


class DebounceTest(unittest.TestCase):
    def test_no_restart_while_files_still_changing(self) -> None:
        base = {"a.py": 1.0, "b.py": 2.0}
        state = _WatchState()
        state, action, _ = _tick(state, base, {"a.py": 1.5, "b.py": 2.0}, now=0.0, settle_sec=8, syntax_check=False)
        self.assertEqual(action, "wait")
        state, action, _ = _tick(state, base, {"a.py": 1.5, "b.py": 2.0}, now=5.0, settle_sec=8, syntax_check=False)
        self.assertEqual(action, "wait")
        state, action, _ = _tick(
            state, base, {"a.py": 1.6, "b.py": 2.0}, now=6.0, settle_sec=8, syntax_check=False
        )
        self.assertEqual(action, "wait")
        state, action, _ = _tick(state, base, {"a.py": 1.6, "b.py": 2.0}, now=14.1, settle_sec=8, syntax_check=False)
        self.assertEqual(action, "restart")

    def test_idle_when_no_drift(self) -> None:
        base = {"a.py": 1.0}
        state = _WatchState()
        state, action, changed = _tick(state, base, base, now=0.0, settle_sec=8, syntax_check=False)
        self.assertEqual(action, "idle")
        self.assertEqual(changed, [])

    def test_syntax_hold_blocks_restart(self) -> None:
        base = {"a.py": 1.0}
        cur = {"a.py": 2.0}
        state = _WatchState()
        bad = lambda _: (False, "bad")
        state, _, _ = _tick(state, base, cur, now=0.0, settle_sec=1, syntax_check=True, syntax_checker=bad)
        state, action, _ = _tick(state, base, cur, now=10.0, settle_sec=1, syntax_check=True, syntax_checker=bad)
        self.assertEqual(action, "syntax_hold")
        ok = lambda _: (True, "")
        _, action2, _ = _tick(state, base, cur, now=10.0, settle_sec=1, syntax_check=True, syntax_checker=ok)
        self.assertEqual(action2, "restart")


class AutoreloadSnapshotTest(unittest.TestCase):
    def test_diff_detects_mtime(self) -> None:
        before = {"a.py": 1.0, "b.py": 2.0}
        after = {"a.py": 1.5, "b.py": 2.0}
        self.assertEqual(_diff_paths(before, after), ["a.py"])

    def test_deleted_py_skips_syntax_check(self) -> None:
        from utils.dev_autoreload import _python_syntax_ok

        ok, err = _python_syntax_ok(["scripts/_tmp_add_hantu.py"])
        self.assertTrue(ok)
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()