"""kis_bridge 라우팅 단위 테스트."""

import unittest
from unittest import mock

from telegram.commands.kis_bridge import dispatch_kis_mirror


class KisBridgeTest(unittest.TestCase):
    def test_login_paper_routes(self) -> None:
        with mock.patch("telegram.commands.kis_bridge.login") as lg, mock.patch(
            "telegram.commands.kis_bridge.format_login_report", return_value="OK"
        ):
            lg.return_value = mock.Mock()
            self.assertEqual(dispatch_kis_mirror("login paper"), "OK")

    def test_r_requires_session(self) -> None:
        with mock.patch("telegram.commands.kis_bridge.is_logged_in", return_value=False):
            out = dispatch_kis_mirror("r")
            self.assertIn("세션", out or "")

    def test_auto_buy_starts_message(self) -> None:
        with mock.patch("kis.kis_session.is_logged_in", return_value=True), mock.patch(
            "kis.kis_auto_buy.run_auto_buy"
        ):
            out = dispatch_kis_mirror("auto buy 1000000")
            self.assertIn("KIS auto buy", out or "")

    def test_jggs_still_unsupported(self) -> None:
        out = dispatch_kis_mirror("jggs")
        self.assertIn("미지원", out or "")

    def test_help_delegates(self) -> None:
        with mock.patch("telegram.commands.kis_bridge.kiwoom_dispatch.dispatch_command", return_value="H"):
            out = dispatch_kis_mirror("help")
            self.assertIn("H", out or "")


if __name__ == "__main__":
    unittest.main()