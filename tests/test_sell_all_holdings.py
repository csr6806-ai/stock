"""sell all — kt00004 명세 필드(stk_acnt_evlt_prst) 보유 인식. python -m unittest tests.test_sell_all_holdings"""

from __future__ import annotations

import unittest
from unittest import mock

from telegram.commands import sell as sell_cmd


class SellAllHoldingsTest(unittest.TestCase):
    def test_fetch_all_prefers_kt00018_tradeable(self) -> None:
        from utils.sellable import SellableHolding

        holdings = [
            SellableHolding("010140", "삼성중공업", 7, 7),
            SellableHolding("005930", "삼성전자", 0, 0),
        ]
        with mock.patch(
            "utils.sellable.fetch_sellable_holdings", return_value=holdings
        ):
            rows = sell_cmd._fetch_all_holdings("https://host")
        self.assertEqual(rows, [("010140", 7, "삼성중공업")])

    def test_fetch_all_falls_back_to_kt00004(self) -> None:
        """kt00018 실패 시 명세 필드 stk_acnt_evlt_prst 로 보유 인식."""
        payload = {
            "return_code": 0,
            "stk_acnt_evlt_prst": [
                {
                    "stk_cd": "A010140",
                    "stk_nm": "삼성중공업",
                    "rmnd_qty": "000000000007",
                },
                {
                    "stk_cd": "A005930",
                    "stk_nm": "삼성전자",
                    "rmnd_qty": "000000000000",
                },
            ],
        }
        with (
            mock.patch(
                "utils.sellable.fetch_sellable_holdings",
                side_effect=RuntimeError("no token"),
            ),
            mock.patch.object(sell_cmd, "fn_kt00004", return_value=payload),
            mock.patch.object(sell_cmd, "get_api_account_number", return_value="12345678"),
        ):
            rows = sell_cmd._fetch_all_holdings("https://host")
        self.assertEqual(rows, [("010140", 7, "삼성중공업")])

    def test_lookup_reads_stk_acnt_evlt_prst(self) -> None:
        payload = {
            "return_code": 0,
            "stk_acnt_evlt_prst": [
                {"stk_cd": "A010140", "stk_nm": "삼성중공업", "rmnd_qty": "000000000007"},
            ],
        }
        with (
            mock.patch.object(sell_cmd, "fn_kt00004", return_value=payload),
            mock.patch.object(sell_cmd, "get_api_account_number", return_value="12345678"),
        ):
            found = sell_cmd._lookup_holding_qty("https://host", "010140")
        self.assertEqual(found, (7, "삼성중공업"))

    def test_sell_all_empty_only_when_no_rows(self) -> None:
        with (
            mock.patch.object(sell_cmd.session, "get_host_url", return_value="https://host"),
            mock.patch.object(sell_cmd, "_fetch_all_holdings", return_value=[]),
        ):
            msg = sell_cmd.handle_sell_all()
        self.assertEqual(msg, "보유 중인 종목이 없습니다.")

    def test_sell_all_places_orders_for_spec_holdings(self) -> None:
        holdings = [("010140", 7, "삼성중공업")]
        with (
            mock.patch.object(sell_cmd.session, "get_host_url", return_value="https://host"),
            mock.patch.object(sell_cmd, "_fetch_all_holdings", return_value=holdings),
            mock.patch.object(sell_cmd, "_place_sell", return_value="매도 주문 접수 완료: 7주") as place,
        ):
            msg = sell_cmd.handle_sell_all()
        place.assert_called_once_with("https://host", "010140", 7, stk_nm="삼성중공업")
        self.assertIn("삼성중공업(010140) 7주", msg)
        self.assertIn("매도 주문 접수 완료", msg)

    def test_sell_all_header_says_market_on_mock(self) -> None:
        from utils.sellable import SellableHolding

        holdings = [SellableHolding("006650", "대한유화", 8, 8)]
        with (
            mock.patch.object(sell_cmd.session, "get_host_url", return_value="https://mockapi.kiwoom.com"),
            mock.patch("utils.sellable.cancel_pending_sells", return_value=(0, 0)),
            mock.patch("utils.sellable.fetch_sellable_holdings", return_value=holdings),
            mock.patch.object(sell_cmd, "_place_sell", return_value="매도 주문 접수 완료: 8주"),
            mock.patch("utils.order_session.is_mock", return_value=True),
        ):
            msg = sell_cmd.handle_sell_all()
        self.assertIn("보유 1종목 전량 시장가 매도", msg)
        self.assertNotIn("최유리", msg)

    def test_sell_all_header_says_best_on_real(self) -> None:
        from utils.sellable import SellableHolding

        holdings = [SellableHolding("006650", "대한유화", 8, 8)]
        with (
            mock.patch.object(sell_cmd.session, "get_host_url", return_value="https://api.kiwoom.com"),
            mock.patch("utils.sellable.cancel_pending_sells", return_value=(0, 0)),
            mock.patch("utils.sellable.fetch_sellable_holdings", return_value=holdings),
            mock.patch.object(sell_cmd, "_place_sell", return_value="매도 주문 접수 완료: 8주"),
            mock.patch("utils.order_session.is_mock", return_value=False),
        ):
            msg = sell_cmd.handle_sell_all()
        self.assertIn("보유 1종목 전량 최유리·SOR 매도", msg)


if __name__ == "__main__":
    unittest.main()
