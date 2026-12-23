"""일일 계좌 리포트 [보유 종목 현황] 비중 표기.  python -m unittest tests.test_report_holdings_weight"""

import unittest
from unittest import mock

from telegram.commands import report

ROWS = [
    {"stk_nm": "포스코퓨처엠", "stk_cd": "A003670", "rmnd_qty": "1", "cur_prc": "171600", "avg_prc": "177900",
     "pl_amt": "-7862", "pl_rt": "-4.4193", "evlt_amt": "170038"},
    {"stk_nm": "삼성에스디에스", "stk_cd": "A018260", "rmnd_qty": "3", "cur_prc": "199900", "avg_prc": "196600",
     "pl_amt": "4552", "pl_rt": "0.7718", "evlt_amt": "594352"},
    {"stk_nm": "한국가스공사", "stk_cd": "A036460", "rmnd_qty": "31", "cur_prc": "36350", "avg_prc": "36050",
     "pl_amt": "-803", "pl_rt": "-0.0719", "evlt_amt": "1116747"},
    {"stk_nm": "카카오뱅크", "stk_cd": "A323410", "rmnd_qty": "112", "cur_prc": "20350", "avg_prc": "19710",
     "pl_amt": "51433", "pl_rt": "2.3299", "evlt_amt": ""},
]


class HoldingsWeightTest(unittest.TestCase):
    def test_weight_on_name_line(self) -> None:
        with (
            mock.patch.object(report, "_account_summary_lines", return_value=[]),
            mock.patch.object(report, "fetch_realized_pnl", return_value=None),
            mock.patch.object(report, "_format_unsettled_section", return_value=[]),
        ):
            # deposit 비움 → 현금 0, 계좌비중 = 보유내 비중과 동일
            text = report.build_report_message({"acnt_evlt_dtl": ROWS}, "host", deposit={})
        total = 170038 + 594352 + 1116747 + 112 * 20350  # 평가금액 없으면 현재가 × 수량
        self.assertIn("[보유 종목 현황] (계좌 비중 높은 순)", text)
        self.assertIn(f"1. 카카오뱅크 (A323410) [계좌비중: {112 * 20350 / total * 100:.2f}%]", text)
        self.assertIn(f"2. 한국가스공사 (A036460) [계좌비중: {1116747 / total * 100:.2f}%]", text)
        self.assertIn(f"3. 삼성에스디에스 (A018260) [계좌비중: {594352 / total * 100:.2f}%]", text)
        self.assertIn(f"4. 포스코퓨처엠 (A003670) [계좌비중: {170038 / total * 100:.2f}%]", text)
        self.assertIn("4. 포스코퓨처엠 (A003670) [계좌비중: 4.09%]", text)
        self.assertIn(" - 보유 수량: 1주 / 매입가: 177,900원", text)

    def test_weight_includes_cash(self) -> None:
        with (
            mock.patch.object(report, "_account_summary_lines", return_value=[]),
            mock.patch.object(report, "fetch_realized_pnl", return_value=None),
            mock.patch.object(report, "_format_unsettled_section", return_value=[]),
        ):
            text = report.build_report_message(
                {"acnt_evlt_dtl": ROWS, "d2_entra": "10000000"},
                "host",
                deposit={"entr": "10000000"},
            )
        stock = 170038 + 594352 + 1116747 + 112 * 20350
        total = stock + 10_000_000
        self.assertIn("현금잔고 비중", text)
        self.assertIn(f"1. 카카오뱅크 (A323410) [계좌비중: {112 * 20350 / total * 100:.2f}%]", text)


if __name__ == "__main__":
    unittest.main()
