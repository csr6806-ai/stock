"""계좌 현황 요약 — 자산 구성(주식+현금잔고) 표기."""

from __future__ import annotations

import unittest
from unittest import mock

from telegram.commands import report
from utils.formatters import format_won_clear


class AssetCompositionTest(unittest.TestCase):
    def test_format_won_clear_units(self) -> None:
        self.assertIn("1.00억", format_won_clear(100_000_536))
        self.assertIn("만원", format_won_clear(88_359_403))
        self.assertEqual(format_won_clear(500), "500원")

    def test_composition_uses_d0_as_primary_total(self) -> None:
        # 계좌번호는 config 시크릿과 겹치지 않는 더미만 사용 (git_sync 보안 검사)
        # D+2+주식 ≈ 1억처럼 보이지만 당일기준(D+0+주식)은 1억 미만
        result = {
            "acnt_no": "10000001",
            "d2_entra": "96123786",
            "entr": "84482653",
            "tot_est_amt": "3876750",
            "aset_evlt_amt": "90000000",
            "tot_pur_amt": "4000000",
            "acnt_evlt_dtl": [],
        }
        deposit = {
            "entr": "84482653",
            "ord_alow_amt": "96123786",
            "pymn_alow_amt": "84482653",
        }
        with (
            mock.patch.object(report, "get_api_account_number", return_value="10000001"),
            mock.patch.object(report, "get_trading_mode_label", return_value="모의투자"),
            mock.patch.object(report, "api_host_label", return_value="모의투자 API"),
            mock.patch.object(report, "config_vs_token_account_message", return_value=""),
        ):
            lines = report._account_summary_lines(result, deposit, realized=None)
        text = "\n".join(lines)
        # 당일기준 총액 = 3,876,750 + 84,482,653 = 88,359,403
        self.assertIn("총자산(당일기준)", text)
        self.assertIn("88,359,403원", text)
        self.assertIn("예수금(D+0)", text)
        self.assertIn("D+2추정예수금", text)
        self.assertIn("100,000,536원", text)  # D+2합산참고
        self.assertIn("1.00억", text)  # D+2합산 병기
        self.assertNotIn("자산 구성: 전체 100,000,536원 = 주식", text)

    def test_holdings_fallback_for_stock_eval(self) -> None:
        result = {
            "d2_entra": "50000000",
            "tot_est_amt": "",
            "tot_pur_amt": "1000000",
            "acnt_evlt_dtl": [
                {"stk_nm": "삼성전자", "stk_cd": "005930", "rmnd_qty": "10", "cur_prc": "70000", "evlt_amt": "700000"},
            ],
        }
        lines = report._asset_composition_lines(
            cash_entr="50000000",
            cash_d2="50000000",
            stock_eval="",
            aset_api="",
            purchase="1000000",
            holdings=result["acnt_evlt_dtl"],
        )
        text = "\n".join(lines)
        self.assertIn("주식 700,000원", text)
        self.assertIn("예수금(D+0) 50,000,000원", text)
        self.assertIn("50,700,000원", text)


class TradingHaltHelperTest(unittest.TestCase):
    def test_is_trading_halted(self) -> None:
        from utils import stock_lookup as sl

        with mock.patch.object(sl, "lookup_stock_meta", return_value={"audit": "거래정지"}):
            self.assertTrue(sl.is_trading_halted("020560"))
        with mock.patch.object(sl, "lookup_stock_meta", return_value={"audit": "정상"}):
            self.assertFalse(sl.is_trading_halted("005930"))


class SellFollowupHaltTest(unittest.TestCase):
    def test_stop_on_halt_cancels_and_skips_reorder(self) -> None:
        from trading import sell_followup as sf

        job = sf.SellFollowupJob(
            host="http://h",
            stk_cd="020560",
            stk_nm="아시아나항공",
            ord_no="123",
            ord_qty=10,
        )
        with (
            mock.patch.object(sf, "_halted", return_value=True),
            mock.patch.object(sf, "_fetch_oso", return_value=[{"ord_no": "123", "stk_cd": "020560", "oso_qty": "10"}]),
            mock.patch.object(sf, "_cancel", return_value=True) as cancel,
            mock.patch.object(sf, "_notify") as notify,
            mock.patch.object(sf, "_place_aggressive_sell") as place,
        ):
            ok = sf._stop_on_halt(job, key="123:020560", row={"ord_no": "123", "stk_cd": "020560"})
        self.assertTrue(ok)
        cancel.assert_called_once()
        place.assert_not_called()
        self.assertTrue(any("거래정지" in str(c) for c in notify.call_args_list))


if __name__ == "__main__":
    unittest.main()
