"""자동매수가 MarketStatus 한글 시장명을 쓰는지 확인.
python -m unittest tests.test_auto_buy_market_status_name
"""

from __future__ import annotations

import unittest
from unittest import mock

from trading.auto_buy import BuyCandidate, apply_filters
from trading.market_analyzer import MarketStatus
from trading.portfolio_manager import Portfolio


def _cand(market: MarketStatus) -> BuyCandidate:
    return BuyCandidate(
        rank=1,
        code="005930",
        name="삼성전자",
        score=70,
        sd_score=60,
        avg_value=1000.0,
        stop=50000,
        market=market,
    )


def _empty_portfolio() -> Portfolio:
    return Portfolio(deposit=10_000_000, total_purchase=0, positions={})


class AutoBuyMarketStatusNameTest(unittest.TestCase):
    def test_panic_filter_uses_kr_name_and_does_not_crash(self) -> None:
        market = MarketStatus("0", "KOSPI", "코스피", change_pct=-4.0)
        self.assertTrue(market.panic)
        cand = _cand(market)
        with mock.patch("trading.auto_buy.auto_stop.registered_codes", return_value=set()), mock.patch(
            "trading.auto_buy.fractional.snapshot", return_value={}
        ), mock.patch(
            "trading.auto_buy.get_auto_buy_settings", return_value={"panic_mode": "block"}
        ), mock.patch(
            "trading.auto_buy.trade_block_reason", return_value=""
        ), mock.patch(
            "trading.auto_buy.buy_block_reason", return_value=""
        ):
            apply_filters([cand], _empty_portfolio())
        self.assertEqual(cand.skip, "시황 악화(코스피 Panic)로 매수 차단")

    def test_panic_review_filter_uses_kr_name(self) -> None:
        market = MarketStatus("10", "KOSDAQ", "코스닥", change_pct=-4.0)
        cand = _cand(market)
        with mock.patch("trading.auto_buy.auto_stop.registered_codes", return_value=set()), mock.patch(
            "trading.auto_buy.fractional.snapshot", return_value={}
        ), mock.patch(
            "trading.auto_buy.get_auto_buy_settings", return_value={"panic_mode": "review"}
        ), mock.patch(
            "trading.auto_buy.trade_block_reason", return_value=""
        ), mock.patch(
            "trading.auto_buy.buy_block_reason", return_value=""
        ):
            apply_filters([cand], _empty_portfolio())
        self.assertEqual(
            cand.skip,
            "시황 악화(코스닥 Panic) → 일반 매수 중단 · 패닉 추매 검토로 대체",
        )

    def test_bear_cut_note_uses_kr_name_and_does_not_crash(self) -> None:
        market = MarketStatus("0", "KOSPI", "코스피")
        market.trend_pts = -2
        self.assertEqual(market.state, "Bear")
        cand = _cand(market)
        self.assertEqual(
            cand.cut_note(),
            "시황 악화(코스피 Bear)로 인해 삼성전자의 매수 비중을 10% 축소 집행합니다.",
        )
