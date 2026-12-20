"""관심종목 스크리너 수치 방어·예외 격리·중복 제거·인덱스 조회 테스트. 실제 네트워크 없음."""

from __future__ import annotations

import asyncio
import math
import re
import unittest
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from trading.recm_total import TotalResult
from trading.watch_screener import (
    ConditionHit,
    WatchScreen,
    _score,
    evaluate_conditions,
    filter_watchlist_conditions,
    format_watch_screener_bugfix_report,
    screen_blocks,
    screen_watchlist,
)
from trading.watchlist_manager import WatchItem

_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def _frame(*, m20_zero: bool = False, high_zero: bool = False, nan_close: bool = False, nan_vol: bool = False, bad_open: bool = False) -> pd.DataFrame:
    n = 70
    close = [100.0] * n
    high = [110.0] * n
    volume = [1000.0] * n
    open_ = [100.0] * n
    if m20_zero:
        close = [0.0] * n
    if high_zero:
        high = [0.0] * n
    if nan_close:
        close[-1] = float("nan")
    if nan_vol:
        volume[-1] = float("nan")
    frame = pd.DataFrame({"close": close, "high": high, "volume": volume, "open": open_})
    if bad_open:
        frame["open"] = frame["open"].astype(object)
        frame.loc[frame.index[-1], "open"] = "bad"
    return frame


def _total() -> TotalResult:
    return TotalResult("watch", "관심종목", 2, "balanced", {}, news=False)


class WatchScreenerBugfixTest(unittest.TestCase):
    def test_evaluate_conditions_zero_m20_high20_no_crash(self) -> None:
        cases = [
            _frame(m20_zero=True),
            _frame(high_zero=True),
            _frame(nan_close=True),
            _frame(nan_vol=True),
            _frame(bad_open=True),
        ]
        for daily in cases:
            passed, missed = evaluate_conditions(daily)
            blob = " ".join(passed + missed).lower()
            self.assertNotIn("nan", blob)
            self.assertNotIn("inf", blob)

    def test_score_isolates_single_ticker_exception(self) -> None:
        good = ConditionHit("005930", "삼성전자", signals=["골든크로스"])
        bad = ConditionHit("000660", "SK하이닉스", signals=["골든크로스"])
        total = _total()

        def _eval(host, code, name, **kwargs):
            if code == "000660":
                raise RuntimeError("chart boom")
            return SimpleNamespace(scored=True, name=name, code=code)

        flow = SimpleNamespace(has_any=True, label="삼성전자(005930)")
        with mock.patch("trading.watch_screener.evaluate_stock", side_effect=_eval), mock.patch(
            "trading.watch_screener.fetch_flow_data", return_value=flow
        ), mock.patch("trading.watch_screener.calculate_smart_score", return_value=SimpleNamespace(total=70)), mock.patch(
            "trading.watch_screener.asyncio.sleep", mock.AsyncMock()
        ):
            asyncio.run(_score("host", [bad, good], total, None))
        self.assertEqual(len(total.ranked), 1)
        self.assertEqual(total.ranked[0].chart.code, "005930")
        self.assertTrue(any("000660" in label or "하이닉스" in label for label in total.failed))

    def test_screen_watchlist_uses_single_asyncio_run(self) -> None:
        calls = {"n": 0}
        real_run = asyncio.run

        def _counting_run(coro):
            calls["n"] += 1
            return real_run(coro)

        with mock.patch("trading.watch_screener.get_market_status", return_value={}), mock.patch(
            "trading.watch_screener.try_portfolio"
        ), mock.patch(
            "trading.watch_screener.filter_watchlist_conditions", mock.AsyncMock(return_value=[])
        ), mock.patch("trading.watch_screener._score", mock.AsyncMock()), mock.patch(
            "trading.watch_screener.asyncio.run", side_effect=_counting_run
        ), mock.patch("trading.watch_cio.apply_watch_cio"):
            screen_watchlist("host", [], log_source=None)
        self.assertEqual(calls["n"], 1)

    def test_filter_deduplicates_codes_before_daily_load(self) -> None:
        codes = ["005930", "000660", "005930", "035420", "000660", "051910", "005930", "035720", "068270", "051910"]
        items = [WatchItem(code, code, "") for code in codes]
        loaded: list[str] = []

        def _load(host, code):
            loaded.append(code)
            return pd.DataFrame()

        with mock.patch("trading.watch_screener.load_daily_frame", side_effect=_load), mock.patch(
            "trading.watch_screener.asyncio.sleep", mock.AsyncMock()
        ):
            hits = asyncio.run(filter_watchlist_conditions("host", items))
        self.assertEqual(len(loaded), 6)
        self.assertEqual(len(hits), 6)
        self.assertEqual(loaded, ["005930", "000660", "035420", "051910", "035720", "068270"])

    def test_screen_blocks_missing_min_score_uses_default(self) -> None:
        screen = WatchScreen(_total())
        with mock.patch("trading.watch_screener.get_watch_settings", return_value={}):
            blocks = screen_blocks(screen)
        self.assertTrue(blocks)
        self.assertIn("60", "\n".join(blocks))

    def test_watch_screen_signals_of_matches_with_index(self) -> None:
        screen = WatchScreen(_total())
        screen.hits = [
            ConditionHit("005930", "삼성전자", signals=["골든크로스", "거래량 급증"]),
            ConditionHit("000660", "SK하이닉스", signals=["눌림목"]),
        ]
        self.assertEqual(screen.signals_of("005930"), ["골든크로스", "거래량 급증"])
        self.assertEqual(screen.signals_of("000660"), ["눌림목"])
        self.assertEqual(screen.signals_of("999999"), [])
        self.assertEqual(screen._ensure_hit_index()["005930"].code, "005930")

    def test_report_blocks_emoji_free(self) -> None:
        text = format_watch_screener_bugfix_report()
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("*", text)
        self.assertIn("-", text)
        self.assertIn(">", text)
        self.assertIsNone(_EMOJI.search(text))

    def test_first_item_skips_leading_sleep(self) -> None:
        sleeps: list[float] = []

        async def _sleep(sec: float) -> None:
            sleeps.append(sec)

        items = [WatchItem("005930", "삼성", ""), WatchItem("000660", "하이닉스", "")]
        with mock.patch("trading.watch_screener.load_daily_frame", return_value=pd.DataFrame()), mock.patch(
            "trading.watch_screener.asyncio.sleep", side_effect=_sleep
        ):
            asyncio.run(filter_watchlist_conditions("host", items))
        self.assertEqual(len(sleeps), 1)

        total = _total()
        hits = [ConditionHit("005930", "삼성", signals=["골든크로스"])]
        chart = SimpleNamespace(scored=False, name="삼성", code="005930")
        sleeps.clear()
        with mock.patch("trading.watch_screener.evaluate_stock", return_value=chart), mock.patch(
            "trading.watch_screener.asyncio.sleep", side_effect=_sleep
        ):
            asyncio.run(_score("host", hits, total, None))
        self.assertEqual(sleeps, [])


if __name__ == "__main__":
    unittest.main()
