"""조건식 번호 정규화·목록 갱신."""

import unittest

from unittest.mock import patch

from api.condition_catalog import normalize_cond_seq, parse_cond_seq_list
from api.ka10172 import _cnsrreq_match, fetch_condition_hits, fetch_condition_stocks_multi


class ConditionCatalogTest(unittest.TestCase):
    def test_normalize_seq(self) -> None:
        self.assertEqual(normalize_cond_seq("01"), "1")
        self.assertEqual(normalize_cond_seq(" 002 "), "2")

    def test_parse_cond_seq_list(self) -> None:
        self.assertEqual(parse_cond_seq_list("0,1,2"), ["0", "1", "2"])
        self.assertEqual(parse_cond_seq_list("0, 1, 01"), ["0", "1"])
        self.assertEqual(parse_cond_seq_list("0 1 2"), ["0", "1", "2"])
        self.assertEqual(parse_cond_seq_list("0  1,2"), ["0", "1", "2"])
        with self.assertRaises(ValueError):
            parse_cond_seq_list("0,a")

    @patch("api.ka10172.fetch_condition_stocks")
    def test_fetch_multi_dedupes(self, mock_fetch) -> None:
        mock_fetch.side_effect = [
            [("005930", "삼성"), ("000660", "SK")],
            [("000660", "SK2"), ("035420", "NAVER")],
        ]
        hits = fetch_condition_hits(["0", "1"])
        self.assertEqual([(c, n) for c, n, _ in hits], [("005930", "삼성"), ("000660", "SK"), ("035420", "NAVER")])
        self.assertEqual(hits[1][2], ["0", "1"])  # SK 는 두 조건식
        mock_fetch.side_effect = [
            [("005930", "삼성"), ("000660", "SK")],
            [("000660", "SK2"), ("035420", "NAVER")],
        ]
        merged = fetch_condition_stocks_multi(["0", "1"])
        self.assertEqual(merged, [("005930", "삼성"), ("000660", "SK"), ("035420", "NAVER")])

    def test_cnsrreq_match_rejects_bare_ack(self) -> None:
        m = _cnsrreq_match("1")
        self.assertFalse(m({"trnm": "CNSRREQ"}))
        self.assertTrue(m({"trnm": "CNSRREQ", "seq": "1", "return_code": 0, "data": []}))


if __name__ == "__main__":
    unittest.main()