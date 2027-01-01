"""매도가능수량·미체결 해제. python -m unittest tests.test_sellable_qty"""

from __future__ import annotations

import unittest
from unittest import mock

from utils.sellable import (
    SellableHolding,
    cancel_pending_sells,
    fetch_sellable_holdings,
    prepare_sell_qty,
    resolve_order_qty,
)


class FetchSellableTest(unittest.TestCase):
    def test_sums_rows_and_reads_tradeable(self) -> None:
        payload = {
            "return_code": 0,
            "acnt_evlt_remn_indv_tot": [
                {
                    "stk_cd": "A020560",
                    "stk_nm": "아시아나항공",
                    "rmnd_qty": "000000000000216",
                    "trde_able_qty": "000000000000000",
                },
                {
                    "stk_cd": "A362320",
                    "stk_nm": "청담글로벌",
                    "rmnd_qty": "000000000000415",
                    "trde_able_qty": "000000000000200",
                },
                {
                    "stk_cd": "A362320",
                    "stk_nm": "청담글로벌",
                    "rmnd_qty": "000000000000000",
                    "trde_able_qty": "000000000000215",
                },
            ],
        }
        with mock.patch("api.kt00018.fn_kt00018", return_value=payload):
            rows = fetch_sellable_holdings("https://host")
        by_cd = {h.code: h for h in rows}
        self.assertEqual(by_cd["020560"].held, 216)
        self.assertEqual(by_cd["020560"].tradeable, 0)
        self.assertEqual(by_cd["362320"].held, 415)
        self.assertEqual(by_cd["362320"].tradeable, 415)


class CancelPendingSellsTest(unittest.TestCase):
    def test_cancels_sell_rows(self) -> None:
        pending = {
            "return_code": 0,
            "oso": [
                {
                    "ord_no": "0000123",
                    "stk_cd": "A362320",
                    "stex_tp": "1",
                    "oso_qty": "415",
                    "io_tp_nm": "매도",
                }
            ],
        }
        with (
            mock.patch("api.ka10075.fn_ka10075", return_value=pending),
            mock.patch(
                "api.kt10000.fn_kt10000_cancel_order",
                return_value={"return_code": 0, "ord_no": "999"},
            ) as cancel,
            mock.patch("utils.sellable.time.sleep"),
        ):
            ok, total = cancel_pending_sells("https://host", "362320")
        self.assertEqual((ok, total), (1, 1))
        cancel.assert_called_once()
        args = cancel.call_args
        self.assertEqual(args.args[1], "0000123")
        self.assertEqual(args.args[2], "362320")


class PrepareSellQtyTest(unittest.TestCase):
    def test_caps_to_tradeable_after_cancel(self) -> None:
        holding = SellableHolding("362320", "청담글로벌", 415, 415)
        with (
            mock.patch("utils.sellable.cancel_pending_sells", return_value=(1, 1)),
            mock.patch("utils.sellable.fetch_sellable_holdings", return_value=[holding]),
        ):
            qty, name, note = prepare_sell_qty("https://host", "362320", 500)
        self.assertEqual(qty, 415)
        self.assertEqual(name, "청담글로벌")
        self.assertIn("취소", note)

    def test_resolve_keeps_zero_when_tradeable_is_zero(self) -> None:
        holding = SellableHolding("020560", "아시아나항공", 216, 0)
        with (
            mock.patch("utils.sellable.cancel_pending_sells", return_value=(0, 0)),
            mock.patch("utils.sellable.fetch_sellable_holdings", return_value=[holding]),
        ):
            qty, note = resolve_order_qty("https://host", "020560", 216, cancel_pending=True)
        self.assertEqual(qty, 0)
        self.assertIn("매매가능 0/216", note)

    def test_resolve_falls_back_only_when_lookup_fails(self) -> None:
        with mock.patch("utils.sellable.prepare_sell_qty", side_effect=RuntimeError("조회 실패")):
            qty, note = resolve_order_qty("https://host", "020560", 7, cancel_pending=False)
        self.assertEqual(qty, 7)
        self.assertEqual(note, "")


class SellAllUsesTradeableTest(unittest.TestCase):
    def test_sell_all_cancels_then_sells_tradeable(self) -> None:
        from telegram.commands import sell as sell_cmd

        holdings = [
            SellableHolding("020560", "아시아나항공", 216, 216),
            SellableHolding("362320", "청담글로벌", 415, 415),
        ]
        with (
            mock.patch.object(sell_cmd.session, "get_host_url", return_value="https://host"),
            mock.patch("utils.sellable.cancel_pending_sells", return_value=(2, 2)),
            mock.patch("utils.sellable.fetch_sellable_holdings", return_value=holdings),
            mock.patch.object(sell_cmd, "_place_sell", return_value="OK") as place,
            mock.patch("time.sleep"),
        ):
            msg = sell_cmd.handle_sell_all()
        self.assertIn("매도 미체결 2/2건 취소", msg)
        self.assertEqual(place.call_count, 2)
        place.assert_any_call("https://host", "020560", 216, stk_nm="아시아나항공")
        place.assert_any_call("https://host", "362320", 415, stk_nm="청담글로벌")

    def test_sell_all_skips_zero_tradeable(self) -> None:
        from telegram.commands import sell as sell_cmd

        holdings = [SellableHolding("020560", "아시아나항공", 216, 0)]
        with (
            mock.patch.object(sell_cmd.session, "get_host_url", return_value="https://host"),
            mock.patch("utils.sellable.cancel_pending_sells", return_value=(0, 0)),
            mock.patch("utils.sellable.fetch_sellable_holdings", return_value=holdings),
            mock.patch.object(sell_cmd, "_place_sell") as place,
        ):
            msg = sell_cmd.handle_sell_all()
        place.assert_not_called()
        self.assertIn("매매가능 0주", msg)


if __name__ == "__main__":
    unittest.main()
