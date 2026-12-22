"""관심종목 매수 동시 실행 방지·예외 격리.  python -m unittest tests.test_watch_trader_safety"""

from __future__ import annotations

import re
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.auto_buy import AutoBuyError, AutoBuyResult
from trading.watch_trader import WatchBuyResult, format_watch_buy_report, run_watch_buy
from trading.watchlist_manager import WatchItem

_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF]")


def _items() -> list[WatchItem]:
    return [WatchItem("005930", "삼성전자", "2026-12-01")]


def _portfolio() -> SimpleNamespace:
    return SimpleNamespace(positions={}, total_assets=100_000_000, weight_cap=20_000_000)


def _screen(hits=None, ranked=None) -> SimpleNamespace:
    total = SimpleNamespace(ranked=list(ranked or []), news_blocked=[], skipped=[], failed=[])
    screen = SimpleNamespace(
        hits=list(hits or []),
        total=total,
        passed=[],
        unpassed=[],
        errors=[],
    )
    screen.signals_of = lambda code: []
    return screen


class WatchTraderSafetyTest(unittest.TestCase):
    def _patches(self, **overrides):
        screen = overrides.pop("screen", _screen())
        patches = {
            "get_watch_settings": mock.patch(
                "trading.watch_trader.get_watch_settings", return_value={"min_score": 70}
            ),
            "get_auto_buy_settings": mock.patch(
                "trading.watch_trader.get_auto_buy_settings",
                return_value={"panic_mode": "block"},
            ),
            "get_market_status": mock.patch(
                "trading.watch_trader.get_market_status", return_value={}
            ),
            "get_portfolio": mock.patch(
                "trading.watch_trader.get_portfolio", return_value=_portfolio()
            ),
            "reconcile": mock.patch("trading.watch_trader.fractional.reconcile"),
            "screen": mock.patch("trading.watch_trader.screen_watchlist", return_value=screen),
            "buy": mock.patch("trading.watch_trader._buy_from_total"),
            "record": mock.patch("trading.watch_trader.record_buy_decisions"),
            "passes": mock.patch("trading.watch_trader.passes_min_score", return_value=True),
        }
        patches.update(overrides)
        return patches

    def _run(self, patches):
        started = [p.start() for p in patches.values()]
        try:
            return run_watch_buy("http://host", 1_000_000, items=_items())
        finally:
            for p in patches.values():
                p.stop()
            del started

    def test_concurrent_second_call_rejected(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def slow_screen(*_a, **_k):
            entered.set()
            release.wait(2)
            return _screen()

        patches = self._patches()
        patches["screen"] = mock.patch("trading.watch_trader.screen_watchlist", side_effect=slow_screen)
        for p in patches.values():
            p.start()
        errors: list[BaseException] = []
        results: list[WatchBuyResult] = []

        def first() -> None:
            try:
                results.append(run_watch_buy("http://host", 1_000_000, items=_items()))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        worker = threading.Thread(target=first)
        worker.start()
        self.assertTrue(entered.wait(2))
        with self.assertRaises(AutoBuyError) as ctx:
            run_watch_buy("http://host", 1_000_000, items=_items())
        self.assertIn("이미 관심종목 매수 실행이 진행 중입니다.", str(ctx.exception))
        release.set()
        worker.join(2)
        for p in patches.values():
            p.stop()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)

    def test_lock_released_after_screen_error(self) -> None:
        patches = self._patches()
        patches["screen"] = mock.patch(
            "trading.watch_trader.screen_watchlist", side_effect=RuntimeError("screen boom")
        )
        for p in patches.values():
            p.start()
        try:
            with self.assertRaises(RuntimeError):
                run_watch_buy("http://host", 1_000_000, items=_items())
        finally:
            for p in patches.values():
                p.stop()
        out = self._run(self._patches())
        self.assertIsInstance(out, WatchBuyResult)

    def test_portfolio_failure_is_fail_fast(self) -> None:
        patches = self._patches()
        patches["get_portfolio"] = mock.patch(
            "trading.watch_trader.get_portfolio", side_effect=RuntimeError("no balance")
        )
        for p in patches.values():
            p.start()
        try:
            with self.assertRaises(AutoBuyError) as ctx:
                run_watch_buy("http://host", 1_000_000, items=_items())
        finally:
            for p in patches.values():
                p.stop()
        self.assertIn("잔고 조회 실패", str(ctx.exception))

    def test_nonfatal_failures_keep_result(self) -> None:
        patches = self._patches()
        patches["get_market_status"] = mock.patch(
            "trading.watch_trader.get_market_status", side_effect=RuntimeError("market down")
        )
        patches["reconcile"] = mock.patch(
            "trading.watch_trader.fractional.reconcile", side_effect=RuntimeError("frac down")
        )
        patches["record"] = mock.patch(
            "trading.watch_trader.record_buy_decisions", side_effect=RuntimeError("log down")
        )
        out = self._run(patches)
        joined = " / ".join(out.post_errors)
        self.assertIn("시황 조회 실패", joined)
        self.assertIn("분할 상태 동기화 실패", joined)
        self.assertIn("매수 결정 로그 기록 실패", joined)
        self.assertGreaterEqual(out.screen_sec, 0.0)
        self.assertGreaterEqual(out.buy_sec, 0.0)

    def test_timing_hold_collected_and_report_capped(self) -> None:
        hits = [
            SimpleNamespace(code=f"{i:06d}", name=f"종목{i}", timing_hold="MTF/페이스 보류")
            for i in range(1, 13)
        ]
        out = self._run(self._patches(screen=_screen(hits=hits)))
        self.assertEqual(len(out.timing_held), 12)
        text = format_watch_buy_report(out)
        self.assertIn("타이밍 보류(timing_hold): 12건", text)
        self.assertIn("외 2건", text)
        self.assertIn("스크리닝", text)
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIsNone(_EMOJI.search(text))
        self.assertNotIn("🚨", text)


if __name__ == "__main__":
    unittest.main()
