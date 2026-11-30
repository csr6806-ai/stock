"""utils.helpers  python -m unittest tests.test_helpers"""

import unittest
from unittest import mock

from utils import helpers


class HelpersTest(unittest.TestCase):
    def test_format_ratio_pct(self) -> None:
        self.assertEqual(helpers.format_ratio_pct(0.55), "55%")
        self.assertEqual(helpers.format_ratio_pct(0.3333333333), "33.33%")

    def test_login_host(self) -> None:
        with mock.patch("utils.helpers.session.get_host_url", return_value="https://x"), \
                mock.patch("utils.helpers.session.get_token", return_value="t"):
            self.assertEqual(helpers.login_host(), "https://x")
        with mock.patch("utils.helpers.session.get_host_url", return_value="https://x"), \
                mock.patch("utils.helpers.session.get_token", return_value=None):
            self.assertIsNone(helpers.login_host())


if __name__ == "__main__":
    unittest.main()