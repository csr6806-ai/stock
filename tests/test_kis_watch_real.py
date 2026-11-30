"""kis watch real 라우팅·평가."""

import unittest
from unittest import mock

from kis.kis_external_portfolio import calculate_external_portfolio_kis
from telegram.commands.kis_bridge import dispatch_kis_mirror
from trading.external_account import Holding, manager


class KisWatchRealTest(unittest.TestCase):
    def test_routes_real_list(self) -> None:
        with mock.patch("trading.external_account.manager.account_names", return_value=["한투", "삼증"]):
            with mock.patch(
                "telegram.commands.watch_real_cmd._accounts_text",
                return_value="등록된 타사 계좌 2개",
            ):
                out = dispatch_kis_mirror("watch real")
                self.assertIn("한투", out or "")

    def test_evaluate_requires_kis_login(self) -> None:
        with mock.patch("kis.kis_session.is_logged_in", return_value=False):
            out = dispatch_kis_mirror("watch real 한투")
            self.assertIn("kis login", out or "")

    def test_calculate_portfolio_kis(self) -> None:
        acct = "_test_kis_real"
        try:
            manager.replace(acct, [Holding("005930", "삼성전자", 10, 70000.0)])
            payload = {"output": {"stck_prpr": "71000", "prdy_ctrt": "1.5"}}
            with mock.patch("kis.kis_external_portfolio.inquire_price", return_value=payload):
                with mock.patch("kis.kis_external_portfolio.time.sleep"):
                    pf = calculate_external_portfolio_kis(acct)
            self.assertEqual(len(pf.evaluated), 1)
            self.assertEqual(pf.evaluated[0].price, 71000)
        finally:
            manager.delete_account(acct)


if __name__ == "__main__":
    unittest.main()