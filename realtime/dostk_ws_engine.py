"""
키움 /api/dostk/websocket 단일 연결 엔진.

모든 WebSocket 기능(조건검색 실시간, CNSRLST 등)은 이 엔진의 한 연결·수신 루프를 공유한다.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import websockets

from realtime.condition_search_stream import (
    extract_code_from_cnsr_row,
    normalize_stk_cd,
)
from realtime.dostk_websocket import _ws_url
from realtime.signal_debounce import get_debouncer, refresh_from_settings
from realtime.ws_inbound_log import log_ws_inbound
from utils.settings import get_jggs_stex_tp

_RECV_TIMEOUT_SEC = 15
_SEARCH_TYPE_REALTIME = "1"
_TRST_GRP_NO = "9"
_QUOTE_REAL_TYPE = "0B"
_HOLDINGS_REG_INTERVAL_SEC = 60.0
_WS_CLOSE_TIMEOUT_SEC = 2
_SHUTDOWN_WAIT_SEC = 3

CodeHandler = Callable[[str, str, str], None]
SnapshotHandler = Callable[[str, list[str]], None]
QuoteHandler = Callable[[str, float], None]
CodesProvider = Callable[[], list[str]]
ResponseMatcher = Callable[[dict[str, Any]], bool]


def _login_ok(code: Any) -> bool:
    return str(code) in ("0", "0.0")


def _tr_ok(code: Any) -> bool:
    if code is None:
        return True
    return str(code) in ("0", "0.0")


def _is_bare_ack(data: dict[str, Any]) -> bool:
    """CNSRREQ 를 같은 연결에서 다시 보내면 실제 응답 직전에 {"trnm": "CNSRREQ"} 만 먼저 온다."""
    return "return_code" not in data and not data.get("seq") and not data.get("data")


def _format_hhmmss(raw: str) -> str:
    s = str(raw).strip()
    if len(s) >= 6 and s[:6].isdigit():
        s = s[:6]
        return f"{s[0:2]}:{s[2:4]}:{s[4:6]}"
    return s


def _real_event_label(action: str, time_raw: str) -> str:
    t = _format_hhmmss(time_raw) if time_raw else ""
    if action == "I":
        return f"편입 {t}".strip() if t else "편입"
    if action == "D":
        return f"이탈 {t}".strip() if t else "이탈"
    return "실시간"


@dataclass
class _CondSearchRun:
    cond_seqs: list[str]
    stop_event: threading.Event
    on_code: CodeHandler
    on_snapshot: SnapshotHandler | None
    should_continue: Callable[[], bool] | None
    stex_tp: str
    subscribed: bool = False
    finished: threading.Event = field(default_factory=threading.Event)


@dataclass
class _TrstQuoteRun:
    stop_event: threading.Event
    should_continue: Callable[[], bool] | None
    get_codes: CodesProvider
    on_quote: QuoteHandler
    log_inbound: bool
    subscribed: bool = False
    last_codes: list[str] = field(default_factory=list)
    finished: threading.Event = field(default_factory=threading.Event)


class DostkWsEngine:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._shutdown = False

        self._ws: websockets.WebSocketClientProtocol | None = None
        self._logged_in = False
        self._send_lock: asyncio.Lock | None = None
        self._connect_lock: asyncio.Lock | None = None
        self._recv_task: asyncio.Task | None = None

        self._rpc_waiters: dict[str, deque[tuple[asyncio.Future, ResponseMatcher | None]]] = {}
        self._cond_run: _CondSearchRun | None = None
        self._trst_run: _TrstQuoteRun | None = None

    def _ensure_thread(self) -> asyncio.AbstractEventLoop:
        if self._thread and self._thread.is_alive() and self._loop:
            return self._loop

        self._shutdown = False
        self._ready.clear()

        def _thread_main() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._send_lock = asyncio.Lock()
            self._connect_lock = asyncio.Lock()
            self._ready.set()
            try:
                loop.run_until_complete(self._keepalive())
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()

        self._thread = threading.Thread(
            target=_thread_main,
            name="dostk-ws-engine",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout=30):
            raise RuntimeError("WebSocket 엔진 스레드 시작 실패")
        assert self._loop is not None
        return self._loop

    async def _keepalive(self) -> None:
        while not self._shutdown:
            await asyncio.sleep(0.25)

    def _run_coro(self, coro: Any, *, timeout: float | None = None) -> Any:
        loop = self._ensure_thread()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result(timeout=timeout)

    async def _send_json(self, payload: dict[str, Any]) -> None:
        assert self._ws is not None and self._send_lock is not None
        text = json.dumps(payload, ensure_ascii=False)
        async with self._send_lock:
            await self._ws.send(text)

    async def _ping_reply(self, raw: str) -> None:
        if self._ws:
            await self._ws.send(raw)

    def _register_rpc_waiter(
        self, expect_trnm: str, match: ResponseMatcher | None = None
    ) -> asyncio.Future:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._rpc_waiters.setdefault(expect_trnm, deque()).append((fut, match))
        return fut

    def _complete_rpc(self, trnm: str, data: dict[str, Any]) -> bool:
        waiters = self._rpc_waiters.get(trnm)
        if not waiters:
            return False
        for entry in list(waiters):
            fut, match = entry
            if fut.done():
                waiters.remove(entry)
                continue
            if match is not None and not match(data):
                continue
            waiters.remove(entry)
            fut.set_result(data)
            return True
        return bool(waiters) and _is_bare_ack(data)

    async def _ensure_recv_task(self) -> None:
        if self._recv_task and not self._recv_task.done():
            return
        self._recv_task = asyncio.create_task(self._recv_forever())

    async def _stop_recv_task(self) -> None:
        """로그인 핸드셰이크 동안 수신 루프를 멈춰 recv 경쟁을 막는다."""
        task = self._recv_task
        self._recv_task = None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _recv_forever(self) -> None:
        while not self._shutdown:
            ws = self._ws
            if ws is None or not self._logged_in:
                # 로그인 핸드셰이크(_connect_and_login)가 recv 독점
                await asyncio.sleep(0.1)
                continue
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            except websockets.ConnectionClosed:
                print("[ws-engine] 연결 종료", flush=True)
                self._logged_in = False
                self._ws = None
                continue

            if raw == "PING":
                await self._ping_reply(raw)
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                print(f"[ws-engine] JSON 파싱 오류: {exc}", flush=True)
                continue

            if data.get("trnm") == "PING":
                await self._ping_reply(raw)
                continue

            await self._handle_inbound(data)

    async def _connect_and_login(self, url: str, token: str) -> None:
        assert self._connect_lock is not None
        async with self._connect_lock:
            if self._ws and self._logged_in:
                await self._ensure_recv_task()
                return

            # 기존 수신 루프가 새 소켓 recv 를 가로채지 않도록 먼저 중지
            await self._stop_recv_task()

            if self._ws:
                try:
                    await self._ws.close()
                except Exception:
                    pass
                self._ws = None
                self._logged_in = False

            self._ws = await websockets.connect(url, close_timeout=_WS_CLOSE_TIMEOUT_SEC)
            print(f"[ws-engine] 연결: {url}", flush=True)
            await self._send_json({"trnm": "LOGIN", "token": token})

            loop = asyncio.get_running_loop()
            deadline = loop.time() + _RECV_TIMEOUT_SEC
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError("WebSocket 로그인 응답 대기 시간이 초과되었습니다.")
                raw = await asyncio.wait_for(self._ws.recv(), timeout=remaining)
                if raw == "PING":
                    await self._ping_reply(raw)
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                trnm = data.get("trnm")
                if trnm == "PING":
                    await self._ping_reply(raw)
                    continue
                if trnm == "LOGIN":
                    if not _login_ok(data.get("return_code")):
                        msg = data.get("return_msg") or "WebSocket 로그인 실패"
                        raise RuntimeError(msg)
                    self._logged_in = True
                    refresh_from_settings().mark_reconnect()
                    print("[ws-engine] 로그인 성공", flush=True)
                    await self._ensure_recv_task()
                    return
                # LOGIN 전에 SYSTEM·잔여 REAL 등이 올 수 있음 — 실패 대신 건너뜀
                print(
                    f"[ws-engine] 로그인 대기 중 메시지 무시: trnm={trnm!r}",
                    flush=True,
                )

    async def _dispatch_cond_real(self, data: dict[str, Any], run: _CondSearchRun) -> None:
        debouncer = get_debouncer()
        for row in data.get("data") or []:
            if not isinstance(row, dict):
                continue
            values = row.get("values") or {}
            cond_seq = str(values.get("841", "")).strip()
            stk_raw = values.get("9001") or row.get("item") or ""
            action = str(values.get("843", "")).upper()
            time_raw = str(values.get("20", "") or "")
            event = _real_event_label(action, time_raw)
            if not stk_raw:
                continue
            code = normalize_stk_cd(str(stk_raw))
            # 이탈은 상태 정리용으로 항상 통과
            if action != "D" and not debouncer.allow(code, event=event, key=cond_seq):
                continue
            run.on_code(cond_seq, code, event)

    def _dispatch_quote_real(self, data: dict[str, Any], run: _TrstQuoteRun) -> None:
        for row in data.get("data") or []:
            if not isinstance(row, dict):
                continue
            values = row.get("values") or {}
            if values.get("841") is not None:
                continue
            raw_item = row.get("item") or values.get("9001") or ""
            if not raw_item:
                continue
            stk_cd = normalize_stk_cd(str(raw_item))
            price = _parse_ws_price(values.get("10"))
            if price is not None:
                run.on_quote(stk_cd, price)

    async def _handle_inbound(self, data: dict[str, Any]) -> None:
        trnm = data.get("trnm")
        if trnm and self._complete_rpc(str(trnm), data):
            return

        trst = self._trst_run
        if trst is not None and trst.log_inbound:
            log_ws_inbound(data)

        if trnm == "REAL":
            if trst is not None:
                self._dispatch_quote_real(data, trst)
            cond = self._cond_run
            if cond is not None:
                await self._dispatch_cond_real(data, cond)
            return

        run = self._cond_run
        if run is None:
            return

        if trnm == "CNSRLST":
            if not _tr_ok(data.get("return_code")):
                msg = data.get("return_msg") or "CNSRLST 실패"
                raise RuntimeError(msg)
            print("[ws-engine] CNSRLST 완료, CNSRREQ 전송", flush=True)
            for seq in run.cond_seqs:
                if run.stop_event.is_set():
                    break
                await self._send_json(
                    {
                        "trnm": "CNSRREQ",
                        "seq": seq,
                        "search_type": _SEARCH_TYPE_REALTIME,
                        "stex_tp": run.stex_tp,
                    },
                )
            print(
                f"[ws-engine] CNSRREQ 등록 (조건식: {', '.join(run.cond_seqs)}, "
                f"stex_tp={run.stex_tp})",
                flush=True,
            )
            run.subscribed = True
            return

        if trnm == "CNSRREQ":
            if _is_bare_ack(data):
                return
            cond_seq = str(data.get("seq", "")).strip()
            if not _tr_ok(data.get("return_code")):
                msg = data.get("return_msg") or "CNSRREQ 오류"
                print(f"[ws-engine] 조건식 {cond_seq}: {msg}", flush=True)
                if run.on_snapshot:
                    run.on_snapshot(cond_seq, [])
                return
            rows = data.get("data") or []
            codes: list[str] = []
            debouncer = get_debouncer()
            for row in rows:
                raw_code = extract_code_from_cnsr_row(row)
                if not raw_code:
                    continue
                code = normalize_stk_cd(raw_code)
                # 재연결 직후 스냅샷 폭주 차단 — 목록 갱신용 on_snapshot 은 유지, on_code 조회 트리거만 억제
                if debouncer.in_snapshot_suppress():
                    debouncer.stats.snapshot_blocked += 1
                    codes.append(code)
                    continue
                codes.append(code)
            if run.on_snapshot:
                run.on_snapshot(cond_seq, codes)
            else:
                for stk_cd in codes:
                    if debouncer.allow(stk_cd, event="조회", key=cond_seq, is_snapshot=True):
                        run.on_code(cond_seq, stk_cd, "조회")
            return

        if trnm == "CNSRCLR":
            seq = str(data.get("seq", "")).strip()
            msg = (data.get("return_msg") or "").strip()
            print(
                f"[ws-engine] CNSRCLR (조건식 {seq}): {msg or '해제 응답'}",
                flush=True,
            )
            return

    async def _send_cnsrclr(self, seqs: list[str]) -> None:
        if not seqs or self._ws is None:
            return
        for seq in seqs:
            await self._send_json({"trnm": "CNSRCLR", "seq": str(seq)})
        print(f"[ws-engine] CNSRCLR 전송 (조건식: {', '.join(seqs)})", flush=True)

    async def _send_quote_reg(self, codes: list[str]) -> None:
        if not codes or self._ws is None:
            return
        await self._send_json(
            {
                "trnm": "REG",
                "grp_no": _TRST_GRP_NO,
                "refresh": "0",
                "data": [{"item": codes, "type": [_QUOTE_REAL_TYPE]}],
            },
        )
        print(f"[ws-engine] REG 0B ({len(codes)}종목)", flush=True)

    async def _send_quote_remove(self) -> None:
        if self._ws is None:
            return
        await self._send_json(
            {
                "trnm": "REMOVE",
                "grp_no": _TRST_GRP_NO,
                "refresh": "0",
                "data": [{"item": [""], "type": [_QUOTE_REAL_TYPE]}],
            },
        )
        print("[ws-engine] REMOVE 0B (trst)", flush=True)

    async def _close_ws_if_idle(self) -> None:
        if self._cond_run is not None and not self._cond_run.stop_event.is_set():
            return
        if self._trst_run is not None and not self._trst_run.stop_event.is_set():
            return
        await self._stop_recv_task()
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
        self._ws = None
        self._logged_in = False

    def _keep_trst_running(self, run: _TrstQuoteRun) -> bool:
        if run.stop_event.is_set():
            return False
        if run.should_continue is not None and not run.should_continue():
            return False
        return True

    async def _run_trst_quotes_async(self, run: _TrstQuoteRun) -> None:
        from utils import session

        try:
            last_reg = 0.0
            while self._keep_trst_running(run) and not self._shutdown:
                token = session.get_token()
                socket_base = session.get_socket_url()
                if not token or not socket_base:
                    print("[ws-engine] trst: 로그인/소켓 URL 없음", flush=True)
                    break

                url = _ws_url(socket_base)
                try:
                    await self._connect_and_login(url, token)
                    now = asyncio.get_running_loop().time()
                    codes = run.get_codes()
                    if codes and (not run.subscribed or now - last_reg >= _HOLDINGS_REG_INTERVAL_SEC):
                        await self._send_quote_reg(codes)
                        run.subscribed = True
                        run.last_codes = list(codes)
                        last_reg = now

                    while self._keep_trst_running(run) and self._ws is not None:
                        await asyncio.sleep(0.5)
                        now = asyncio.get_running_loop().time()
                        if now - last_reg < _HOLDINGS_REG_INTERVAL_SEC:
                            continue
                        codes = run.get_codes()
                        if codes != run.last_codes:
                            if codes:
                                await self._send_quote_reg(codes)
                                run.last_codes = list(codes)
                            elif run.subscribed:
                                await self._send_quote_remove()
                                run.subscribed = False
                                run.last_codes = []
                            last_reg = now

                    if run.subscribed:
                        await self._send_quote_remove()
                        run.subscribed = False

                    if run.stop_event.is_set() or self._shutdown:
                        break
                    if run.should_continue is not None and not run.should_continue():
                        await asyncio.sleep(0.5)
                        continue
                    await asyncio.sleep(1)
                except Exception as exc:
                    print(f"[ws-engine] trst 시세 세션 오류: {exc}", flush=True)
                    if run.subscribed:
                        try:
                            await self._send_quote_remove()
                        except Exception:
                            pass
                        run.subscribed = False
                    self._logged_in = False
                    await self._close_ws_if_idle()
                    if not self._keep_trst_running(run):
                        break
                    await asyncio.sleep(1)
        finally:
            run.finished.set()
            if self._trst_run is run:
                self._trst_run = None

    def _keep_cond_running(self, run: _CondSearchRun) -> bool:
        if run.stop_event.is_set():
            return False
        if run.should_continue is not None and not run.should_continue():
            return False
        return True

    async def _run_cond_search_async(self, run: _CondSearchRun) -> None:
        from utils import session

        try:
            while self._keep_cond_running(run) and not self._shutdown:
                token = session.get_token()
                socket_base = session.get_socket_url()
                if not token or not socket_base:
                    print("[ws-engine] 로그인/소켓 URL 없음", flush=True)
                    break

                url = _ws_url(socket_base)
                try:
                    await self._connect_and_login(url, token)
                    await self._send_json({"trnm": "CNSRLST"})
                    print("[ws-engine] CNSRLST 요청 (조건검색 세션)", flush=True)

                    while self._keep_cond_running(run) and self._ws is not None:
                        await asyncio.sleep(0.5)

                    if run.subscribed:
                        await self._send_cnsrclr(list(run.cond_seqs))
                        run.subscribed = False

                    if run.stop_event.is_set() or self._shutdown:
                        break
                    if run.should_continue is not None and not run.should_continue():
                        await asyncio.sleep(0.5)
                        continue
                    await asyncio.sleep(1)
                except Exception as exc:
                    print(f"[ws-engine] 조건검색 세션 오류: {exc}", flush=True)
                    if run.subscribed:
                        try:
                            await self._send_cnsrclr(list(run.cond_seqs))
                        except Exception:
                            pass
                        run.subscribed = False
                    self._logged_in = False
                    await self._close_ws_if_idle()
                    if not self._keep_cond_running(run):
                        break
                    await asyncio.sleep(1)
        finally:
            run.finished.set()
            if self._cond_run is run:
                self._cond_run = None

    async def _rpc_async(
        self,
        url: str,
        token: str,
        payload: dict[str, Any],
        expect_trnm: str,
        timeout: float,
        match: ResponseMatcher | None,
    ) -> dict[str, Any]:
        await self._connect_and_login(url, token)
        await self._ensure_recv_task()
        waiter = self._register_rpc_waiter(expect_trnm, match)
        await self._send_json(payload)
        try:
            return await asyncio.wait_for(waiter, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TimeoutError("WebSocket 응답 대기 시간이 초과되었습니다.") from exc

    def request_after_login(
        self,
        socket_base: str,
        token: str,
        payload: dict[str, Any],
        *,
        expect_trnm: str,
        timeout: float = _RECV_TIMEOUT_SEC,
        match: ResponseMatcher | None = None,
    ) -> dict[str, Any]:
        """match 가 있으면 match(응답)이 True 인 expect_trnm 응답만 받는다."""
        url = _ws_url(socket_base)
        return self._run_coro(
            self._rpc_async(url, token, payload, expect_trnm, timeout, match),
            timeout=timeout + 10,
        )

    def start_condition_search(
        self,
        cond_seqs: list[str],
        stop_event: threading.Event,
        *,
        on_code: CodeHandler,
        on_snapshot: SnapshotHandler | None = None,
        should_continue: Callable[[], bool] | None = None,
        stex_tp: str | None = None,
    ) -> None:
        if not cond_seqs:
            return

        stex = (stex_tp or get_jggs_stex_tp()).upper()
        if stex not in ("K", "A"):
            stex = "A"

        pending = list(dict.fromkeys(str(s) for s in cond_seqs))
        run = _CondSearchRun(
            cond_seqs=pending,
            stop_event=stop_event,
            on_code=on_code,
            on_snapshot=on_snapshot,
            should_continue=should_continue,
            stex_tp=stex,
        )

        if self._cond_run is not None and not self._cond_run.stop_event.is_set():
            raise RuntimeError("조건검색 WebSocket 세션이 이미 실행 중입니다.")

        self._cond_run = run
        try:
            self._run_coro(self._run_cond_search_async(run), timeout=None)
        except (concurrent.futures.CancelledError, asyncio.CancelledError):
            pass

    def start_trailing_quotes(
        self,
        stop_event: threading.Event,
        *,
        get_codes: CodesProvider,
        on_quote: QuoteHandler,
        should_continue: Callable[[], bool] | None = None,
        log_inbound: bool = True,
    ) -> None:
        if self._trst_run is not None and not self._trst_run.stop_event.is_set():
            raise RuntimeError("트레일링 스탑 WebSocket 시세 구독이 이미 실행 중입니다.")

        run = _TrstQuoteRun(
            stop_event=stop_event,
            should_continue=should_continue,
            get_codes=get_codes,
            on_quote=on_quote,
            log_inbound=log_inbound,
        )
        self._trst_run = run
        try:
            self._run_coro(self._run_trst_quotes_async(run), timeout=None)
        except (concurrent.futures.CancelledError, asyncio.CancelledError):
            pass

    def shutdown(self) -> None:
        if self._cond_run:
            self._cond_run.stop_event.set()
        if self._trst_run:
            self._trst_run.stop_event.set()
        in_engine_thread = threading.current_thread() is self._thread
        if self._loop and self._loop.is_running() and not in_engine_thread:

            async def _close() -> None:
                if self._ws:
                    try:
                        await self._ws.close()
                    except Exception:
                        pass

            try:
                asyncio.run_coroutine_threadsafe(_close(), self._loop).result(
                    timeout=_SHUTDOWN_WAIT_SEC
                )
            except Exception:
                pass
        self._shutdown = True
        if self._thread and self._thread.is_alive() and not in_engine_thread:
            self._thread.join(timeout=_SHUTDOWN_WAIT_SEC)


_engine: DostkWsEngine | None = None
_engine_lock = threading.Lock()


def get_engine() -> DostkWsEngine:
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = DostkWsEngine()
        return _engine


def shutdown_engine() -> None:
    global _engine
    with _engine_lock:
        if _engine is not None:
            _engine.shutdown()
            _engine = None


def _parse_ws_price(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        cleaned = str(raw).replace(",", "").strip()
        return abs(float(cleaned))
    except ValueError:
        return None
