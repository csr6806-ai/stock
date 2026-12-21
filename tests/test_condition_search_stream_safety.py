"""조건검색 스트림 재연결·예외 격리·스레드 안전.
python -m unittest tests.test_condition_search_stream_safety
"""

from __future__ import annotations

import json
import re
import threading
import unittest
from unittest import mock

from realtime.condition_search_stream import ConditionSearchStream

_CFG = {
    "reconnect_enabled": True,
    "reconnect_base_sec": 0.2,
    "reconnect_max_sec": 0.2,
    "reconnect_jitter_ratio": 0.0,
    "reconnect_max_attempts": 0,
    "reconnect_reset_after_sec": 60.0,
    "ping_interval_sec": 25,
    "ping_timeout_sec": 10,
    "log_throttle_sec": 0.0,
}


class _FakeWS:
    def __init__(self, url, on_open=None, on_message=None, on_error=None, on_close=None):
        self.url = url
        self.on_open = on_open
        self.on_message = on_message
        self.on_error = on_error
        self.on_close = on_close
        self.sent: list[str] = []
        self.closed = False
        self.forever_kwargs = {}

    def send(self, payload):
        if self.closed:
            raise OSError("closed")
        self.sent.append(payload)

    def close(self):
        self.closed = True

    def run_forever(self, **kwargs):
        self.forever_kwargs = kwargs
        if self.on_open:
            self.on_open(self)


def _stream(stop, on_code=None, **kwargs) -> ConditionSearchStream:
    cfg = dict(_CFG)
    cfg.update(kwargs.pop("cfg", {}))
    return ConditionSearchStream(
        "wss://example",
        "tok-old",
        ["1"],
        stop,
        on_code=on_code,
        cfg=cfg,
        **kwargs,
    )


class MessageIsolationTest(unittest.TestCase):
    def test_bad_frames_do_not_raise(self) -> None:
        stop = threading.Event()
        stream = _stream(stop)
        ws = _FakeWS("wss://example")
        for payload in ("{bad", "", "[]", "123", 123):
            stream._on_message(ws, payload)
        snap = stream.health_snapshot()
        self.assertEqual(snap["invalid_json_count"], 5)
        self.assertFalse(ws.closed)

    def test_handler_error_and_leave_bypass(self) -> None:
        stop = threading.Event()

        def boom(*_args):
            raise RuntimeError("handler")

        stream = _stream(stop, on_code=boom)
        stream._debouncer.allow = lambda *a, **k: False
        stream._emit("1", "005930", "편입")
        self.assertEqual(stream.health_snapshot()["debounce_drop_count"], 1)
        stream._emit("1", "005930", "이탈")
        snap = stream.health_snapshot()
        self.assertEqual(snap["leave_pass_count"], 1)
        self.assertEqual(snap["handler_error_count"], 1)


class ReconnectLoopTest(unittest.TestCase):
    def test_reconnects_until_stop(self) -> None:
        stop = threading.Event()
        calls = {"n": 0}

        class App(_FakeWS):
            def run_forever(self, **kwargs):
                calls["n"] += 1
                if calls["n"] >= 3:
                    stop.set()

        stream = _stream(stop)
        with mock.patch("realtime.condition_search_stream.WebSocketApp", App):
            stream.run()
        self.assertEqual(calls["n"], 3)
        self.assertEqual(stream.health_snapshot()["reconnect_count"], 2)

    def test_max_attempts_stops(self) -> None:
        stop = threading.Event()
        calls = {"n": 0}

        class App(_FakeWS):
            def run_forever(self, **kwargs):
                calls["n"] += 1

        stream = _stream(stop, cfg={"reconnect_max_attempts": 2})
        with mock.patch("realtime.condition_search_stream.WebSocketApp", App):
            stream.run()
        self.assertEqual(calls["n"], 2)
        self.assertFalse(stop.is_set())

    def test_token_provider_and_fallback(self) -> None:
        stop = threading.Event()
        tokens: list[str] = []
        calls = {"n": 0}

        class App(_FakeWS):
            def run_forever(self, **kwargs):
                calls["n"] += 1
                super().run_forever(**kwargs)
                tokens.append(json.loads(self.sent[0])["token"])
                if calls["n"] >= 2:
                    stop.set()

        stream = _stream(stop, token_provider=lambda: "tok-new")
        with mock.patch("realtime.condition_search_stream.WebSocketApp", App):
            stream.run()
        self.assertEqual(tokens, ["tok-old", "tok-new"])

        stop2 = threading.Event()
        tokens2: list[str] = []
        calls2 = {"n": 0}

        class App2(_FakeWS):
            def run_forever(self, **kwargs):
                calls2["n"] += 1
                super().run_forever(**kwargs)
                tokens2.append(json.loads(self.sent[0])["token"])
                if calls2["n"] >= 2:
                    stop2.set()

        def bad_provider():
            raise RuntimeError("no token")

        stream2 = _stream(stop2, token_provider=bad_provider)
        with mock.patch("realtime.condition_search_stream.WebSocketApp", App2):
            stream2.run()
        self.assertEqual(tokens2, ["tok-old", "tok-old"])

    def test_reconnect_disabled_runs_once(self) -> None:
        stop = threading.Event()
        calls = {"n": 0}

        class App(_FakeWS):
            def run_forever(self, **kwargs):
                calls["n"] += 1

        stream = _stream(stop, cfg={"reconnect_enabled": False})
        with mock.patch("realtime.condition_search_stream.WebSocketApp", App):
            stream.run()
        self.assertEqual(calls["n"], 1)


class CloseSafetyTest(unittest.TestCase):
    def test_concurrent_send_and_close(self) -> None:
        stop = threading.Event()
        stream = _stream(stop)
        ws = _FakeWS("wss://example")
        stream._ws = ws
        errors: list[BaseException] = []

        def sender():
            try:
                for _ in range(40):
                    stream._safe_send(ws, {"trnm": "PING"})
            except BaseException as exc:
                errors.append(exc)

        def closer():
            try:
                stream.close()
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=sender) for _ in range(4)]
        threads.append(threading.Thread(target=closer))
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2)
        self.assertTrue(all(not t.is_alive() for t in threads))
        self.assertEqual(errors, [])

    def test_health_report_format(self) -> None:
        stream = _stream(threading.Event())
        text = stream.format_health_report()
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("*", text)
        self.assertIn(">", text)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF]", text))


if __name__ == "__main__":
    unittest.main()
