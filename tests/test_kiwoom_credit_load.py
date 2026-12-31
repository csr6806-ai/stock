"""ka10013 신용 잔고 조회는 응답 본문만 받아 수급 분석에 넣는다.
python -m unittest tests.test_kiwoom_credit_load
"""

from __future__ import annotations

import unittest
from unittest import mock

from trading.kiwoom_tr_manager import FlowData, _load_credit


class CreditLoadTest(unittest.TestCase):
    def test_reads_body_without_unpacking_pair(self) -> None:
        data = FlowData(stk_cd="005930")
        body = {
            "return_code": 0,
            "crd_trde_trend": [
                {"dt": "20261230", "remn": "1200", "remn_rt": "4.5"},
                {"dt": "20261229", "remn": "0", "remn_rt": "0"},
            ],
        }
        with mock.patch("trading.kiwoom_tr_manager.fn_ka10013", return_value=body) as call:
            _load_credit("https://host", data)
        call.assert_called_once_with("https://host", "005930")
        self.assertEqual(len(data.credit), 1)
        self.assertEqual(data.credit[0].balance, 1200)
        self.assertEqual(data.credit[0].balance_rate, 4.5)


if __name__ == "__main__":
    unittest.main()
