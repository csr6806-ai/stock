"""auto trade 승인 모드 · 조건검색 출처.  python -m unittest tests.test_auto_trade_confirm"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from api.ka10172 import fetch_condition_hits, fetch_condition_stocks_multi
from trading.auto_buy import BuyCandidate, _cond_source_text, _rank_lines
from utils.settings import (
    get_auto_trade_confirm,
    require_trade_confirm,
    set_auto_trade_confirm,
)


class CondSourceTest(unittest.TestCase):
    @patch("api.ka10172.fetch_condition_stocks")
    def test_hits_keep_all_sources(self, mock_fetch) -> None:
        mock_fetch.side_effect = [
            [("005930", "삼성"), ("000660", "SK")],
            [("000660", "SK2"), ("035420", "NAVER")],
        ]
        hits = fetch_condition_hits(["0", "1"])
        by = {c: seqs for c, _, seqs in hits}
        self.assertEqual(by["005930"], ["0"])
        self.assertEqual(by["000660"], ["0", "1"])
        self.assertEqual(by["035420"], ["1"])
        self.assertEqual([(c, n) for c, n, _ in hits], [("005930", "삼성"), ("000660", "SK"), ("035420", "NAVER")])

    def test_rank_lines_show_cond(self) -> None:
        c = BuyCandidate(
            1, "005930", "삼성전자", 70, 60, 1000.0, 60000,
            cond_seqs=["0", "2"],
        )
        c.skip = "테스트"
        with patch("trading.auto_buy.condition_label", side_effect=lambda s: f"조건식{s}"):
            text = "\n".join(_rank_lines(c))
            self.assertIn("조건검색: 조건식0 · 조건식2", text)
            self.assertEqual(_cond_source_text(c), "조건식0 · 조건식2")


class TradeConfirmTest(unittest.TestCase):
    def test_set_and_aliases(self) -> None:
        with patch("utils.settings.load_settings", return_value={}), patch(
            "utils.settings.save_settings"
        ), patch(
            "utils.settings._merged_block", return_value={"confirm": "confirm"}
        ):
            self.assertEqual(set_auto_trade_confirm("자동"), "auto")
            self.assertEqual(set_auto_trade_confirm("manual"), "confirm")
            self.assertIsNone(set_auto_trade_confirm("nope"))

    def test_paper_never_requires_confirm(self) -> None:
        with patch("utils.session.get_trading_mode", return_value="paper"), patch(
            "utils.settings.get_auto_trade_confirm", return_value="confirm"
        ):
            self.assertFalse(require_trade_confirm())

    def test_real_respects_setting(self) -> None:
        with patch("utils.session.get_trading_mode", return_value="real"), patch(
            "utils.settings.get_auto_trade_confirm", return_value="confirm"
        ):
            self.assertTrue(require_trade_confirm())
        with patch("utils.session.get_trading_mode", return_value="real"), patch(
            "utils.settings.get_auto_trade_confirm", return_value="auto"
        ):
            self.assertFalse(require_trade_confirm())

    def test_default_confirm(self) -> None:
        with patch("utils.settings._merged_block", return_value={}):
            self.assertEqual(get_auto_trade_confirm(), "confirm")


if __name__ == "__main__":
    unittest.main()
