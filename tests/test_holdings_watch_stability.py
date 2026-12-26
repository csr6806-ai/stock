"""보유종목 감시 락 · 세션 지문 · 장마감 격리 · 실패 백오프."""

from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import patch

import trading.holdings_watch as hw


def _reset_state() -> None:
    hw._stop_event.set()
    thread = hw._thread
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=1.0)
    hw._stop_event.clear()
    hw._thread = None
    hw._prev = None
    hw._was_market_open = False
    hw._session_fingerprint = None
    hw._consecutive_failures = 0


class HoldingsWatchStabilityTest(unittest.TestCase):
    def setUp(self) -> None:
        _reset_state()

    def tearDown(self) -> None:
        hw.stop_holdings_watch(timeout=1.0)
        _reset_state()

    def test_concurrent_start_creates_one_worker(self) -> None:
        started = threading.Event()

        def fake_loop() -> None:
            started.set()
            hw._stop_event.wait(timeout=2.0)

        with patch.object(hw, "_loop", side_effect=fake_loop):
            threads = [threading.Thread(target=hw.start_holdings_watch) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=2.0)
            self.assertTrue(started.wait(timeout=1.0))
            workers = [t for t in threading.enumerate() if t.name == "holdings-watch" and t.is_alive()]
            self.assertEqual(len(workers), 1)
            hw.stop_holdings_watch(timeout=1.0)

    def test_fingerprint_change_during_fetch_discards_snapshot(self) -> None:
        baseline = {"005930": (3, "삼성전자")}
        hw._prev = dict(baseline)
        hw._session_fingerprint = "real|host|111"
        hw._was_market_open = True
        fps = iter(["real|host|111", "paper|host|222"])

        with patch.object(hw, "is_market_open", return_value=True), patch.object(
            hw, "_current_session_fingerprint", side_effect=lambda: next(fps)
        ), patch.object(hw, "_fetch_snapshot", return_value={"000660": (9, "SK하이닉스")}), patch.object(
            hw, "record_fill_from_holdings"
        ) as record:
            hw._tick()
        self.assertEqual(hw._prev, baseline)
        record.assert_not_called()

    def test_runtime_error_fingerprint_keeps_previous_snapshot(self) -> None:
        baseline = {"005930": (3, "삼성전자")}
        hw._prev = dict(baseline)
        hw._session_fingerprint = "real|host|111"
        with patch("trading.holdings_watch.get_api_account_number", side_effect=RuntimeError("no account")), patch(
            "utils.session.get_trading_mode", return_value="real"
        ), patch("utils.session.get_host_url", return_value="host"):
            self.assertIsNone(hw._current_session_fingerprint())
        with patch.object(hw, "is_market_open", return_value=True), patch.object(
            hw, "_current_session_fingerprint", return_value=None
        ), patch.object(hw, "_fetch_snapshot") as fetch:
            wait = hw._tick()
        fetch.assert_not_called()
        self.assertEqual(hw._prev, baseline)
        self.assertEqual(wait, 10.0)

    def test_bad_holdings_response_returns_none(self) -> None:
        for payload in (None, ["bad"], {"return_code": 0, "broken": True}):
            with patch("utils.session.get_host_url", return_value="host"), patch(
                "utils.session.get_token", return_value="tok"
            ), patch("trading.holdings_watch.get_api_account_number", return_value="1"), patch(
                "api.kt00004.fn_kt00004", return_value=payload
            ), patch(
                "trading.holdings_watch.holdings_rows",
                side_effect=(lambda result: (_ for _ in ()).throw(TypeError("bad rows")))
                if isinstance(payload, dict)
                else (lambda result: []),
            ):
                self.assertIsNone(hw._fetch_snapshot())

    def test_close_report_failure_does_not_retry_forever(self) -> None:
        hw._was_market_open = True
        hw._prev = {"005930": (1, "삼성전자")}
        with patch.object(hw, "is_market_open", return_value=False), patch.object(
            hw, "finalize_day_and_report", side_effect=RuntimeError("report boom")
        ) as report:
            wait = hw._tick()
            self.assertFalse(hw._was_market_open)
            self.assertIsNone(hw._prev)
            self.assertEqual(wait, hw._OFF_MARKET_SLEEP_SEC)
            hw._tick()
        self.assertEqual(report.call_count, 1)

    def test_backoff_then_success_restores_poll_interval(self) -> None:
        hw._was_market_open = True
        hw._session_fingerprint = "real|host|111"
        with patch.object(hw, "is_market_open", return_value=True), patch.object(
            hw, "_current_session_fingerprint", return_value="real|host|111"
        ), patch.object(hw, "_fetch_snapshot", return_value=None):
            waits = [hw._tick() for _ in range(4)]
        self.assertEqual(waits, [10.0, 20.0, 40.0, 60.0])

        clock = {"t": 100.0}

        def fake_mono() -> float:
            return clock["t"]

        def fake_fetch():
            clock["t"] += 2.5
            return {"005930": (1, "삼성전자")}

        with patch.object(hw, "is_market_open", return_value=True), patch.object(
            hw, "_current_session_fingerprint", return_value="real|host|111"
        ), patch.object(hw, "_fetch_snapshot", side_effect=fake_fetch), patch.object(
            hw.time, "monotonic", side_effect=fake_mono
        ):
            wait = hw._tick()
        self.assertEqual(hw._consecutive_failures, 0)
        self.assertAlmostEqual(wait, 7.5)


if __name__ == "__main__":
    unittest.main()
