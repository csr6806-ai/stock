"""한투(KIS) 격리 연동 — 네트워크 없이 mock 검증.  python -m unittest tests.test_kis_integration"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from kis import kis_account, kis_adapter, kis_client, kis_session
from kis.kis_config import KisCredentials
from kis.kis_session import TokenCacheRow, cache_put, token_cache_path
from telegram.commands import kis_cmd
from trading.smart_score import calculate_smart_score


class TrIdTest(unittest.TestCase):
    def test_paper_maps_t_to_v(self) -> None:
        self.assertEqual(kis_client.resolve_tr_id("TTTC8434R", "paper"), "VTTC8434R")
        self.assertEqual(kis_client.resolve_tr_id("TTTC0802U", "paper"), "VTTC0802U")

    def test_real_keeps_t(self) -> None:
        self.assertEqual(kis_client.resolve_tr_id("TTTC8434R", "real"), "TTTC8434R")


_FAKE = KisCredentials(
    "paper",
    "https://openapivts.koreainvestment.com:29443",
    "ws://x",
    "app",
    "sec",
    "50123456",
    "01",
    "",
)


class TokenCacheTest(unittest.TestCase):
    def test_cache_hit_skips_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kis_token_cache.json"
            with mock.patch.object(kis_session, "token_cache_path", return_value=path):
                exp = (datetime.now() + timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
                cache_put("paper", TokenCacheRow("cached-token", exp, datetime.now().isoformat(timespec="seconds")))
                with mock.patch("kis.kis_session.load_credentials", return_value=_FAKE), \
                        mock.patch("kis.kis_config.validate_credentials", return_value=None), \
                        mock.patch("kis.kis_auth.issue_access_token") as issue, \
                        mock.patch.object(kis_account, "inquire_balance_summary") as bal:
                    bal.return_value = kis_account.BalanceSummary(1, 0, 0, 0, 0.0, 0)
                    from kis.kis_auth import login

                    login("paper")
                    issue.assert_not_called()

    def test_expired_cache_calls_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kis_token_cache.json"
            with mock.patch.object(kis_session, "token_cache_path", return_value=path):
                exp = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
                cache_put("paper", TokenCacheRow("old", exp, datetime.now().isoformat(timespec="seconds")))
                with mock.patch("kis.kis_session.load_credentials", return_value=_FAKE), \
                        mock.patch("kis.kis_config.validate_credentials", return_value=None), \
                        mock.patch(
                            "kis.kis_auth.issue_access_token",
                            return_value=("new-token", datetime.now() + timedelta(hours=23)),
                        ) as issue, mock.patch.object(kis_account, "inquire_balance_summary") as bal:
                    bal.return_value = kis_account.BalanceSummary(1, 0, 0, 0, 0.0, 0)
                    from kis.kis_auth import login

                    login("paper")
                    issue.assert_called_once()


class AdapterTest(unittest.TestCase):
    _SAMPLE = {
        "output1": [
            {
                "pdno": "005930",
                "prdt_name": "삼성전자",
                "hldg_qty": "10",
                "pchs_avg_pric": "70000",
                "prpr": "72000",
                "pchs_amt": "700000",
                "evlu_amt": "720000",
            }
        ],
        "output2": [{"nxdy_excc_amt": "5000000", "pchs_amt_smtl_amt": "700000", "tot_evlu_amt": "720000"}],
    }

    def test_portfolio_adapter(self) -> None:
        pf = kis_adapter.to_standard_portfolio(self._SAMPLE)
        self.assertEqual(pf.deposit, 5_000_000)
        self.assertEqual(pf.total_purchase, 700_000)
        pos = pf.positions["005930"]
        self.assertEqual((pos.qty, pos.avg_price), (10, 70000))

    def test_investor_adapter(self) -> None:
        rows = [
            {
                "stck_bsop_date": "20251128",
                "stck_clpr": "70000",
                "prsn_ntby_tr_pbmn": "1000000000",
                "frgn_ntby_tr_pbmn": "-500000000",
                "orgn_ntby_tr_pbmn": "200000000",
            }
        ]
        days = kis_adapter.investor_rows_to_days(rows)
        self.assertEqual(days[0].dt, "2025-11-28")
        self.assertEqual(days[0].foreign, -500)

    def test_flow_scores_without_crash(self) -> None:
        flow = kis_adapter.to_standard_flow_data("005930", stk_nm="삼성전자", fetch=False)
        calculate_smart_score(flow)


class OrderBodyTest(unittest.TestCase):
    def test_order_body_strings(self) -> None:
        from kis.kis_order import _cash_order_body

        with mock.patch("kis.kis_order.get_credentials", return_value=_FAKE):
            body = _cash_order_body(pdno="005930", qty=3, ord_dvsn="01", ord_unpr=0)
        self.assertEqual(body["ORD_QTY"], "3")
        self.assertEqual(body["ORD_UNPR"], "0")
        self.assertEqual(body["PDNO"], "005930")

    def test_cash_order_maps_tr(self) -> None:
        with mock.patch("kis.kis_order.get_credentials", return_value=_FAKE), \
                mock.patch("kis.kis_order.get_mode", return_value="paper"), \
                mock.patch("kis.kis_order.holding_qty", return_value=10), \
                mock.patch("kis.kis_client.issue_hashkey", return_value="hk"), \
                mock.patch("kis.kis_client._request") as req:
            req.return_value = {
                "msg1": "OK",
                "output": {"ODNO": "123", "ORD_TMD": "093000", "KRX_FWDG_ORD_ORGNO": "06010"},
            }
            from kis.kis_order import order_cash_sell

            r = order_cash_sell("005930", 1)
            self.assertEqual(r.order_no, "123")
            self.assertEqual(req.call_args.kwargs["tr_id"], "VTTC0011U")
            self.assertEqual(req.call_args.kwargs.get("header_extra"), {"hashkey": "hk"})


class WebSocketParseTest(unittest.TestCase):
    def test_pipe_tick(self) -> None:
        from kis.kis_websocket import parse_ws_payload

        raw = "0|H0STCNT0|001|005930^153045^71000^5^-500^-0.70^0^0^0^0^0^0^0^12345^0^0^0^0^85.5"
        tick = parse_ws_payload(raw)
        self.assertIsNotNone(tick)
        assert tick is not None
        self.assertEqual(tick.pdno, "005930")
        self.assertEqual(tick.price, 71000)
        self.assertEqual(tick.volume, 12345)

    def test_approval_key_cached(self) -> None:
        with mock.patch("kis.kis_websocket.get_credentials", return_value=_FAKE), mock.patch(
            "kis.kis_websocket.get_approval_key", return_value="cached"
        ):
            from kis.kis_websocket import issue_approval_key

            self.assertEqual(issue_approval_key(), "cached")


class FormatTest(unittest.TestCase):
    def test_no_emoji_in_login_format(self) -> None:
        from kis.kis_auth import LoginResult

        bal = kis_account.BalanceSummary(10_000_000, 0, 0, 0, 0.0, 0)
        text = kis_cmd.format_login_report(
            LoginResult("paper", "https://openapivts.koreainvestment.com:29443", True, datetime(2026, 11, 30, 23, 30), bal)
        )
        self.assertIn("[1] 한국투자증권 로그인 결과", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


if __name__ == "__main__":
    unittest.main()