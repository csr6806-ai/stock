"""server_halt 플래그 · halt 명령 파싱 검증."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from utils import server_halt


class ServerHaltFlagTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.flag = Path(self._tmp.name) / "server_halt.flag"
        self._flag_patch = mock.patch.object(server_halt, "FLAG_PATH", self.flag)
        self._flag_patch.start()

    def tearDown(self) -> None:
        self._flag_patch.stop()
        self._tmp.cleanup()

    def test_set_clear_halt(self) -> None:
        self.assertFalse(server_halt.is_halted())
        path = server_halt.set_halt(reason="test", by="unit")
        self.assertEqual(path, self.flag)
        self.assertTrue(server_halt.is_halted())
        info = server_halt.halt_info()
        assert info is not None
        self.assertEqual(info["reason"], "test")
        self.assertEqual(info["by"], "unit")
        self.assertIn("at", info)
        raw = json.loads(self.flag.read_text(encoding="utf-8"))
        self.assertEqual(raw["reason"], "test")
        self.assertTrue(server_halt.clear_halt())
        self.assertFalse(server_halt.is_halted())
        self.assertFalse(server_halt.clear_halt())

    def test_halt_status_and_help(self) -> None:
        from telegram.commands.halt_cmd import handle_halt

        msg = handle_halt(["status"])
        self.assertIn("OFF", msg)
        server_halt.set_halt(reason="local switch", by="telegram")
        msg = handle_halt(["status"])
        self.assertIn("ON", msg)
        self.assertIn("local switch", msg)
        help_msg = handle_halt(["weird"])
        self.assertIn("사용법", help_msg)
        self.assertIn("halt", help_msg)

    def test_unhalt_clears_flag(self) -> None:
        from telegram.commands.halt_cmd import handle_unhalt

        server_halt.set_halt(reason="x", by="y")
        with mock.patch("telegram.commands.halt_cmd.start_cloud_units", return_value=["start ok"]):
            msg = handle_unhalt()
        self.assertFalse(server_halt.is_halted())
        self.assertIn("해제", msg)
        self.assertIn("start ok", msg)

    def test_dispatch_recognizes_halt(self) -> None:
        from telegram.commands import dispatch

        with mock.patch("telegram.commands.halt_cmd.handle_halt", return_value="halt-ok") as h:
            out = dispatch.dispatch_command("halt status")
        self.assertEqual(out, "halt-ok")
        h.assert_called_once()
        with mock.patch("telegram.commands.halt_cmd.handle_unhalt", return_value="unhalt-ok") as u:
            out = dispatch.dispatch_command("unhalt")
        self.assertEqual(out, "unhalt-ok")
        u.assert_called_once()


if __name__ == "__main__":
    unittest.main()
