"""실시간 WebSocket 엔진 동시성·누수·백오프 안정성 테스트. 실제 네트워크 호출 없음."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import unittest
from unittest import mock

from realtime.dostk_ws_engine import (
    DostkWsEngine,
    _parse_ws_price,
    format_ws_engine_stability_report,
)


_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.closed = False
        self.state = mock.Mock(name="OPEN")
        self.state.name = "OPEN"
        self._inbox: asyncio.Queue[str] = asyncio.Queue()
        self._send_active = 0
        self.max_send_active = 0
        self.send_calls = 0

    async def send(self, raw: str) -> None:
        self._send_active += 1
        self.max_send_active = max(self.max_send_active, self._send_active)
        self.send_calls += 1
        await asyncio.sleep(0.02)
        self.sent.append(raw)
        self._send_active -= 1

    async def recv(self) -> str:
        return await self._inbox.get()

    async def close(self) -> None:
        self.closed = True
        self.state.name = "CLOSED"


class EngineStabilityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = DostkWsEngine()

    def tearDown(self) -> None:
        self.engine.shutdown()

    def test_ensure_thread_spawns_single_thread_concurrently(self) -> None:
        loops: list[object] = []
        errors: list[BaseException] = []

        def _call() -> None:
            try:
                loops.append(self.engine._ensure_thread())
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=_call) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len(loops), 5)
        self.assertEqual(len({id(loop) for loop in loops}), 1)
        named = [t for t in threading.enumerate() if t.name == "dostk-ws-engine" and t.is_alive()]
        self.assertEqual(len(named), 1)

    def test_ping_reply_serializes_with_send_lock(self) -> None:
        loop = self.engine._ensure_thread()
        ws = _FakeWS()

        async def _run() -> None:
            self.engine._ws = ws
            self.engine._logged_in = True
            await asyncio.gather(
                self.engine._ping_reply("PING"),
                self.engine._send_json({"trnm": "PING"}),
                self.engine._ping_reply("PING"),
            )
            self.engine._ws = None
            await self.engine._ping_reply("PING")

        asyncio.run_coroutine_threadsafe(_run(), loop).result(timeout=5)
        self.assertEqual(ws.max_send_active, 1)
        self.assertGreaterEqual(ws.send_calls, 3)

    def test_rpc_timeout_removes_waiter(self) -> None:
        loop = self.engine._ensure_thread()

        async def _run() -> None:
            with mock.patch.object(self.engine, "_connect_and_login", mock.AsyncMock()), mock.patch.object(
                self.engine, "_ensure_recv_task", mock.AsyncMock()
            ), mock.patch.object(self.engine, "_send_json", mock.AsyncMock()):
                with self.assertRaises(TimeoutError):
                    await self.engine._rpc_async("ws://x", "tok", {"trnm": "CNSRLST"}, "CNSRLST", 0.05, None)
            leftover = sum(len(q) for q in self.engine._rpc_waiters.values())
            self.assertEqual(leftover, 0)

        asyncio.run_coroutine_threadsafe(_run(), loop).result(timeout=5)

    def test_login_failure_closes_ws_and_resets_state(self) -> None:
        loop = self.engine._ensure_thread()
        ws = _FakeWS()

        async def _timeout_login() -> None:
            async def _never() -> str:
                await asyncio.sleep(30)
                return ""

            ws.recv = _never  # type: ignore[method-assign]
            with mock.patch("realtime.dostk_ws_engine.websockets.connect", mock.AsyncMock(return_value=ws)), mock.patch(
                "realtime.dostk_ws_engine._RECV_TIMEOUT_SEC", 0.05
            ):
                with self.assertRaises(TimeoutError):
                    await self.engine._connect_and_login("ws://x", "tok")
            self.assertTrue(ws.closed)
            self.assertIsNone(self.engine._ws)
            self.assertFalse(self.engine._logged_in)

        asyncio.run_coroutine_threadsafe(_timeout_login(), loop).result(timeout=5)

        ws2 = _FakeWS()

        async def _bad_login() -> None:
            await ws2._inbox.put(json.dumps({"trnm": "LOGIN", "return_code": "1", "return_msg": "no"}))
            with mock.patch("realtime.dostk_ws_engine.websockets.connect", mock.AsyncMock(return_value=ws2)):
                with self.assertRaises(RuntimeError):
                    await self.engine._connect_and_login("ws://x", "tok")
            self.assertTrue(ws2.closed)
            self.assertIsNone(self.engine._ws)
            self.assertFalse(self.engine._logged_in)

        asyncio.run_coroutine_threadsafe(_bad_login(), loop).result(timeout=5)

    def test_recv_forever_survives_bad_json_and_callback_error(self) -> None:
        loop = self.engine._ensure_thread()
        ws = _FakeWS()
        seen: list[str] = []

        def _boom(code: str, price: float) -> None:
            seen.append(code)
            raise RuntimeError("quote boom")

        run = mock.Mock()
        run.log_inbound = False
        run.on_quote = _boom
        self.engine._trst_run = run

        async def _run() -> None:
            self.engine._ws = ws
            self.engine._logged_in = True
            task = asyncio.create_task(self.engine._recv_forever())
            await ws._inbox.put("[]")
            await ws._inbox.put("123")
            await ws._inbox.put(json.dumps({"trnm": "REAL", "data": {"bad": True}}))
            await ws._inbox.put(
                json.dumps(
                    {
                        "trnm": "REAL",
                        "data": [{"item": "005930", "values": {"10": "70000"}}],
                    }
                )
            )
            deadline = time.time() + 2
            while time.time() < deadline and not seen:
                await asyncio.sleep(0.05)
            self.assertFalse(task.done())
            self.engine._shutdown = True
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run_coroutine_threadsafe(_run(), loop).result(timeout=5)
        self.assertEqual(seen, ["005930"])

    def test_parse_ws_price_rejects_nan_inf_and_type_error(self) -> None:
        for raw in (None, "NaN", "inf", "-inf", "abc", "1e10000"):
            self.assertIsNone(_parse_ws_price(raw))
        self.assertEqual(_parse_ws_price("70,000"), 70000.0)

    def test_backoff_delay_bounds_and_reset(self) -> None:
        with mock.patch("realtime.dostk_ws_engine.random.uniform", return_value=1.0):
            delays = [self.engine._reconnect_delay(n) for n in range(1, 8)]
        self.assertEqual(delays[:6], [1.0, 2.0, 4.0, 8.0, 16.0, 30.0])
        self.assertEqual(delays[6], 30.0)
        with mock.patch("realtime.dostk_ws_engine.random.uniform", return_value=0.8):
            self.assertGreaterEqual(self.engine._reconnect_delay(1), 0.5)
        with mock.patch("realtime.dostk_ws_engine.random.uniform", return_value=1.2):
            self.assertLessEqual(self.engine._reconnect_delay(6), 30.0)
            self.assertLessEqual(self.engine._reconnect_delay(20), 30.0)

        # 로그인 성공 직후 attempt 리셋은 세션 루프가 담당. 지연 계산 자체는 attempt 입력에만 의존.
        with mock.patch("realtime.dostk_ws_engine.random.uniform", return_value=1.0):
            self.assertEqual(self.engine._reconnect_delay(1), 1.0)

    def test_shared_session_error_keeps_login_when_peer_active(self) -> None:
        loop = self.engine._ensure_thread()
        cond = mock.Mock()
        cond.stop_event = threading.Event()
        self.engine._cond_run = cond
        self.engine._logged_in = True
        self.engine._ws = _FakeWS()

        async def _run() -> None:
            # 트레일링 쪽만 실패해도 조건검색이 살아 있으면 로그인을 내리지 않는다
            self.engine._trst_run = None
            await self.engine._close_ws_if_idle()

        asyncio.run_coroutine_threadsafe(_run(), loop).result(timeout=5)
        self.assertTrue(self.engine._logged_in)
        self.assertIsNotNone(self.engine._ws)

    def test_ws_gen_change_resends_cnsrlst(self) -> None:
        sent: list[str] = []

        async def _send(payload):
            sent.append(str(payload.get("trnm")))

        from realtime.dostk_ws_engine import _CondSearchRun

        started = time.time()

        def _continue() -> bool:
            return time.time() - started < 1.6

        stop = threading.Event()

        async def _session() -> None:
            self.engine._ws = _FakeWS()
            self.engine._logged_in = True
            self.engine._ws_gen = 1
            with mock.patch.object(self.engine, "_connect_and_login", mock.AsyncMock()), mock.patch.object(
                self.engine, "_send_json", side_effect=_send
            ), mock.patch("utils.session.get_token", return_value="tok"), mock.patch(
                "utils.session.get_socket_url", return_value="ws://x"
            ):
                task = asyncio.create_task(
                    self.engine._run_cond_search_async(
                        _CondSearchRun(
                            cond_seqs=["0"],
                            stop_event=stop,
                            on_code=lambda *a: None,
                            on_snapshot=None,
                            should_continue=_continue,
                            stex_tp="A",
                        )
                    )
                )
                await asyncio.sleep(0.2)
                self.engine._ws_gen = 2
                self.engine._signal_wake()
                await asyncio.sleep(0.8)
                stop.set()
                self.engine._signal_wake()
                await asyncio.wait_for(task, timeout=3)

        loop = self.engine._ensure_thread()
        asyncio.run_coroutine_threadsafe(_session(), loop).result(timeout=8)
        self.assertGreaterEqual(sent.count("CNSRLST"), 2)

    def test_inbound_log_error_does_not_drop_quote(self) -> None:
        seen: list[str] = []
        run = mock.Mock()
        run.log_inbound = True
        run.on_quote = lambda code, price: seen.append(code)
        self.engine._trst_run = run
        data = {"trnm": "REAL", "data": [{"item": "005930", "values": {"10": "70000"}}]}

        async def _run() -> None:
            with mock.patch("realtime.dostk_ws_engine.log_ws_inbound", side_effect=OSError("disk")):
                await self.engine._handle_inbound(data)

        loop = self.engine._ensure_thread()
        asyncio.run_coroutine_threadsafe(_run(), loop).result(timeout=5)
        self.assertEqual(seen, ["005930"])

    def test_reordered_and_duplicate_codes_skip_reg(self) -> None:
        self.assertEqual(
            self.engine._normalize_codes(["005930", "000660"]),
            self.engine._normalize_codes(["000660", "005930"]),
        )
        self.assertEqual(self.engine._normalize_codes(["005930", "005930"]), ["005930"])

    def test_request_timeout_cancels_future(self) -> None:
        future = mock.Mock()
        future.result.side_effect = TimeoutError("late")
        with mock.patch.object(self.engine, "_ensure_thread", return_value=mock.Mock()), mock.patch(
            "realtime.dostk_ws_engine.asyncio.run_coroutine_threadsafe", return_value=future
        ):
            with self.assertRaises(TimeoutError):
                self.engine.request_after_login("ws://x", "tok", {"trnm": "CNSRLST"}, expect_trnm="CNSRLST", timeout=0.01)
        future.cancel.assert_called()

    def test_real_frame_extracts_rows_once(self) -> None:
        run = mock.Mock()
        run.log_inbound = False
        run.on_quote = lambda *a: None
        self.engine._trst_run = run
        data = {"trnm": "REAL", "data": [{"item": "005930", "values": {"10": "70000"}}]}
        calls = {"n": 0}
        original = self.engine._payload_rows

        def _count(payload):
            calls["n"] += 1
            return original(payload)

        async def _run() -> None:
            with mock.patch.object(self.engine, "_payload_rows", side_effect=_count):
                await self.engine._handle_inbound(data)

        loop = self.engine._ensure_thread()
        asyncio.run_coroutine_threadsafe(_run(), loop).result(timeout=5)
        self.assertEqual(calls["n"], 1)

    def test_stability_report_emoji_free(self) -> None:
        text = format_ws_engine_stability_report()
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("*", text)
        self.assertIn("-", text)
        self.assertIn(">", text)
        self.assertIsNone(_EMOJI.search(text))


if __name__ == "__main__":
    unittest.main()
