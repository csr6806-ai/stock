"""한투 실시간 WebSocket — 접속키 발급 + 국내주식 체결가(H0STCNT0) 온디맨드 1틱.

명세: kis_docs/apis/실시간 (웹소켓) 접속키 발급.md · 국내주식 실시간체결가 (KRX).md
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from dataclasses import dataclass

from kis.kis_session import KisSessionError, get_approval_key, get_credentials, set_approval_key

TR_REALTIME_EXEC = "H0STCNT0"


@dataclass(frozen=True)
class RealtimeTick:
    pdno: str
    time: str
    price: int
    change: int
    change_rate: float
    volume: int
    strength: float


def issue_approval_key(*, force: bool = False) -> str:
    """POST /oauth2/Approval — WebSocket 헤더용 (REST 토큰과 별도)."""
    if not force:
        cached = get_approval_key()
        if cached:
            return cached
    creds = get_credentials()
    if not creds:
        raise KisSessionError("한투 로그인이 필요합니다.")
    url = creds.host_url.rstrip("/") + "/oauth2/Approval"
    body = json.dumps(
        {
            "grant_type": "client_credentials",
            "appkey": creds.app_key,
            "secretkey": creds.app_secret,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json; charset=UTF-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise KisSessionError(f"접속키 HTTP {exc.code}: {raw[:200]}") from exc
    except OSError as exc:
        raise KisSessionError(f"접속키 요청 실패: {exc}") from exc
    key = str(payload.get("approval_key") or "").strip()
    if not key:
        raise KisSessionError(payload.get("msg1") or payload.get("msg") or "approval_key 없음")
    set_approval_key(key)
    return key


def _subscribe_frame(tr_key: str, *, tr_type: str = "1") -> str:
    approval = issue_approval_key()
    return json.dumps(
        {
            "header": {
                "approval_key": approval,
                "custtype": "P",
                "tr_type": tr_type,
                "content-type": "utf-8",
            },
            "body": {"input": {"tr_id": TR_REALTIME_EXEC, "tr_key": tr_key.zfill(6)}},
        },
        ensure_ascii=False,
    )


def _int_field(raw: str) -> int:
    text = str(raw or "").replace(",", "").strip()
    if not text:
        return 0
    try:
        return int(float(text))
    except ValueError:
        return 0


def _float_field(raw: str) -> float:
    text = str(raw or "").replace(",", "").strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def parse_h0stcnt0_fields(fields: list[str]) -> RealtimeTick | None:
    """H0STCNT0 실시간 본문(^ 구분) — 주요 필드만."""
    if len(fields) < 14:
        return None
    return RealtimeTick(
        pdno=fields[0].strip(),
        time=fields[1].strip(),
        price=_int_field(fields[2]),
        change=_int_field(fields[4]),
        change_rate=_float_field(fields[5]),
        volume=_int_field(fields[13]),
        strength=_float_field(fields[18]) if len(fields) > 18 else 0.0,
    )


def parse_ws_payload(raw: str) -> RealtimeTick | None:
    text = raw.strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except ValueError:
            return None
        body = payload.get("body") or {}
        if str(body.get("msg1") or "").upper().find("SUCCESS") >= 0:
            return None
        return None
    if "|" not in text:
        return None
    parts = text.split("|")
    if len(parts) < 4:
        return None
    if parts[0] == "1":
        return None
    if parts[1] != TR_REALTIME_EXEC:
        return None
    record = parts[3]
    fields = record.split("^")
    return parse_h0stcnt0_fields(fields)


async def _fetch_tick_async(stk_cd: str, timeout: float) -> RealtimeTick:
    import websockets

    creds = get_credentials()
    if not creds:
        raise KisSessionError("한투 로그인이 필요합니다.")
    ws_url = creds.socket_url.strip()
    if not ws_url:
        raise KisSessionError("config socket URL 이 비어 있습니다.")
    code = stk_cd.strip().zfill(6)
    sub = _subscribe_frame(code)
    unsub = _subscribe_frame(code, tr_type="2")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    async with websockets.connect(ws_url, open_timeout=min(timeout, 10)) as ws:
        await ws.send(sub)
        while loop.time() < deadline:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            tick = parse_ws_payload(str(raw))
            if tick is not None and tick.price > 0:
                try:
                    await ws.send(unsub)
                except Exception:
                    pass
                return tick
    raise KisSessionError(f"실시간 체결 수신 시간 초과 ({timeout:.0f}s) — 장중·종목코드를 확인하세요.")


def fetch_realtime_tick(stk_cd: str, *, timeout: float | None = None) -> RealtimeTick:
    from utils.settings import get_kis

    sec = float(timeout if timeout is not None else get_kis().get("ws_tick_timeout_sec", 8))
    try:
        return asyncio.run(_fetch_tick_async(stk_cd, sec))
    except KisSessionError:
        raise
    except Exception as exc:
        raise KisSessionError(f"WebSocket 오류: {exc}") from exc