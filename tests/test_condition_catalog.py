"""조건식 번호 정규화·목록 갱신."""

import unittest

from api.condition_catalog import normalize_cond_seq
from api.ka10172 import _cnsrreq_match


class ConditionCatalogTest(unittest.TestCase):
    def test_normalize_seq(self) -> None:
        self.assertEqual(normalize_cond_seq("01"), "1")
        self.assertEqual(normalize_cond_seq(" 002 "), "2")

    def test_cnsrreq_match_rejects_bare_ack(self) -> None:
        m = _cnsrreq_match("1")
        self.assertFalse(m({"trnm": "CNSRREQ"}))
        self.assertTrue(m({"trnm": "CNSRREQ", "seq": "1", "return_code": 0, "data": []}))


if __name__ == "__main__":
    unittest.main()