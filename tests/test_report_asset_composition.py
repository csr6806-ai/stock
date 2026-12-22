"""계좌 현황 요약 — 자산 구성(주식+현금잔고) 표기."""

from __future__ import annotations

import unittest
from unittest import mock

from telegram.commands import report


class AssetCompositionTest(unittest.TestCase):
    def test_composition_shows_cash_and_stock_share(self) -> None:
        # 계좌번호는 config 시크릿과 겹치지 않는 더미만 사용 (git_sync 보안 검사)
        result = {
            "acnt_no": "10000001",
            "d2_entra": "72202425",
            "entr": "90604494",
            "tot_est_amt": "27976020",
            "aset_evlt_amt": "72202425",
            "tot_pur_amt": "27878738",
            "acnt_evlt_dtl": [],
        }
        deposit = {
            "entr": "90604494",
            "ord_alow_amt": "72202425",
            "pymn_alow_amt": "90604494",
        }
        with (
            mock.patch.object(report, "get_api_account_number", return_value="10000001"),
            mock.patch.object(report, "get_trading_mode_label", return_value="모의투자"),
            mock.patch.object(report, "api_host_label", return_value="모의투자 API"),
            mock.patch.object(report, "config_vs_token_account_message", return_value=""),
        ):
            lines = report._account_summary_lines(result, deposit, realized=None)
        text = "\n".join(lines)
        self.assertIn("자산 구성: 전체 100,178,445원", text)
        self.assertIn("주식 27,976,020원 (27.9%)", text)
        self.assertIn("현금잔고 72,202,425원 (72.1%)", text)
        self.assertIn("현금잔고: D+2 72,202,425원", text)
        self.assertIn("결제 전 예수금(D+0): 90,604,494원", text)
        self.assertIn("실제 주문 가능 현금(D+2)보다 큼", text)
        self.assertNotIn("예탁자산평가액(API): 72,202,425원", text)
        self.assertIn("총매입금액: 27,878,738원", text)

    def test_paper_d0_starting_cash_is_not_shown_as_available(self) -> None:
        lines = report._asset_composition_lines(
            cash_entr="100000000",
            cash_d2="90720562",
            stock_eval="8969220",
            aset_api="90720562",
            purchase="8839542",
            holdings=[],
            ord_alow="90720562",
            pymn_alow="92399930",
        )
        text = "\n".join(lines)
        self.assertIn("전체 99,689,782원", text)
        self.assertIn("현금잔고: D+2 90,720,562원", text)
        self.assertIn("주문가능 90,720,562원", text)
        self.assertIn("결제 전 예수금(D+0): 100,000,000원", text)
        self.assertNotIn("예수금(D+0) 100,000,000원", text)
        self.assertNotIn("예탁자산평가액(API)", text)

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
        self.assertIn("현금잔고 50,000,000원", text)
        self.assertIn("전체 50,700,000원", text)


if __name__ == "__main__":
    unittest.main()
