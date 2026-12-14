"""한투 REST 공통 호출 — http_gate 와 분리된 Rate limit.

OAuth: kis_docs/apis/접근토큰발급(P).md · 폐기: 접근토큰폐기(P).md
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from typing import Any

from kis.kis_config import load_credentials
from kis.kis_session import KisSessionError, get_credentials, get_mode, get_token, mark_token_issued

_issue_lock = threading.Lock()
_rate_lock = threading.Lock()
_call_times: deque[float] = deque()


def resolve_tr_id(tr_id: str, mode: str | None = None) -> str:
    """실전 TTTC* ↔ 모의 VTTC* (첫 T 만 V 로 치환)."""
    mode = mode or get_mode() or "paper"
    tr_id = str(tr_id).strip()
    if mode == "paper" and tr_id.startswith("T") and not tr_id.startswith("V"):
        return "V" + tr_id[1:]
    if mode == "real" and tr_id.startswith("V"):
        return "T" + tr_id[1:]
    return tr_id


def _rps_limit() -> float:
    from utils.settings import get_kis

    cfg = get_kis()
    mode = get_mode() or str(cfg.get("default_mode") or "paper")
    return float(cfg.get("real_rps", 15.0) if mode == "real" else cfg.get("paper_rps", 1.8))


def _throttle() -> None:
    limit = _rps_limit()
    if limit <= 0:
        return
    min_gap = 1.0 / limit
    with _rate_lock:
        now = time.monotonic()
        while _call_times and now - _call_times[0] > 1.0:
            _call_times.popleft()
        if _call_times:
            wait = min_gap - (now - _call_times[-1])
            if wait > 0:
                time.sleep(wait)
        _call_times.append(time.monotonic())


def _headers(tr_id: str, *, tr_cont: str = "", extra: dict[str, str] | None = None) -> dict[str, str]:
    creds = get_credentials()
    if not creds or not get_token():
        raise KisSessionError("한투 로그인이 필요합니다. (kis login paper | kis login real)")
    h = {
        "Content-Type": "application/json; charset=UTF-8",
        "authorization": f"Bearer {get_token()}",
        "appkey": creds.app_key,
        "appsecret": creds.app_secret,
        "tr_id": resolve_tr_id(tr_id),
        "custtype": "P",
    }
    if tr_cont:
        h["tr_cont"] = tr_cont
    if extra:
        h.update(extra)
    return h


def _request(
    method: str,
    path: str,
    *,
    tr_id: str,
    query: dict[str, str] | None = None,
    body: dict | None = None,
    tr_cont: str = "",
    header_extra: dict[str, str] | None = None,
    retries: int = 3,
    _reauth_tried: bool = False,
) -> dict[str, Any]:
    # 재시작 후에도 캐시 토큰으로 자동 복원 (키움은 매번 login 필요)
    if not get_credentials() or not get_token():
        try:
            from kis.kis_auth import ensure_session

            ensure_session()
        except Exception as exc:
            raise KisSessionError(f"한투 세션이 없습니다. (kis login paper | kis login real) — {exc}") from exc
    creds = get_credentials()
    if not creds:
        raise KisSessionError("한투 세션이 없습니다.")
    url = creds.host_url.rstrip("/") + path
    if query:
        from urllib.parse import urlencode

        url += "?" + urlencode(query)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    last_err = ""
    for attempt in range(retries):
        _throttle()
        req = urllib.request.Request(
            url, data=data, method=method, headers=_headers(tr_id, tr_cont=tr_cont, extra=header_extra)
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                tr_h = resp.headers.get("tr_cont") or resp.headers.get("Tr_cont")
                if tr_h:
                    payload["_tr_cont"] = str(tr_h).strip()
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
            except ValueError:
                raise KisSessionError(f"한투 HTTP {exc.code}: {raw[:200]}") from exc
        except OSError as exc:
            last_err = str(exc)
            time.sleep(0.5 * (attempt + 1))
            continue
        msg_cd = str(payload.get("msg_cd") or "")
        msg1 = str(payload.get("msg1") or "")
        rt_cd = str(payload.get("rt_cd") or "")
        if msg_cd == "EGW00201" or "초당" in msg1:
            time.sleep(min(2.0 ** attempt, 8.0))
            continue
        # 만료 토큰 → 1회 강제 재발급 후 동일 요청 재시도
        if not _reauth_tried and (
            msg_cd in ("EGW00123", "EGW00121")
            or ("만료" in msg1 and "token" in msg1.lower())
            or "만료된 token" in msg1
        ):
            from kis.kis_auth import ensure_session

            ensure_session(mode=get_mode(), force_reissue=True)
            return _request(
                method,
                path,
                tr_id=tr_id,
                query=query,
                body=body,
                tr_cont=tr_cont,
                header_extra=header_extra,
                retries=retries,
                _reauth_tried=True,
            )
        if rt_cd not in ("0", "0.0", "") and payload.get("rt_cd") is not None:
            raise KisSessionError(payload.get("msg1") or payload.get("msg_cd") or f"한투 오류 rt_cd={rt_cd}")
        return payload
    raise KisSessionError(last_err or "한투 API 호출 실패")


def kis_get(path: str, *, tr_id: str, query: dict[str, str] | None = None, tr_cont: str = "") -> dict[str, Any]:
    return _request("GET", path, tr_id=tr_id, query=query, tr_cont=tr_cont)


def kis_post(path: str, *, tr_id: str, body: dict, tr_cont: str = "") -> dict[str, Any]:
    return _request("POST", path, tr_id=tr_id, body=body, tr_cont=tr_cont)


def issue_hashkey(body: dict) -> str:
    """POST /uapi/hashkey — 주문 BODY 무결성용 (국내주식 주문 등)."""
    creds = get_credentials()
    if not creds:
        raise KisSessionError("한투 세션이 없습니다.")
    url = creds.host_url.rstrip("/") + "/uapi/hashkey"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    _throttle()
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=UTF-8",
            "appkey": creds.app_key,
            "appsecret": creds.app_secret,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise KisSessionError(f"hashkey HTTP {exc.code}: {raw[:200]}") from exc
    except OSError as exc:
        raise KisSessionError(f"hashkey 요청 실패: {exc}") from exc
    h = str(payload.get("HASH") or payload.get("hash") or "").strip()
    if not h:
        raise KisSessionError(payload.get("msg1") or payload.get("msg") or "hashkey(HASH) 없음")
    return h


def kis_post_order(path: str, *, tr_id: str, body: dict) -> dict[str, Any]:
    """hashkey 헤더를 붙여 POST (주문 TR)."""
    hk = issue_hashkey(body)
    return _request("POST", path, tr_id=tr_id, body=body, header_extra={"hashkey": hk})


def issue_access_token(mode: str) -> tuple[str, datetime]:
    """POST /oauth2/tokenP — 1분 1회 제한 · 네트워크 오류 최대 3회 재시도(키움 login 과 동일)."""
    from kis.kis_session import parse_expires, should_wait_before_issue
    from kis.kis_config import validate_credentials

    wait = should_wait_before_issue()
    if wait > 0:
        time.sleep(wait)

    creds = load_credentials(mode)
    err = validate_credentials(creds)
    if err:
        raise KisSessionError(err)
    url = creds.host_url.rstrip("/") + "/oauth2/tokenP"
    body = json.dumps(
        {"grant_type": "client_credentials", "appkey": creds.app_key, "appsecret": creds.app_secret},
        ensure_ascii=False,
    ).encode("utf-8")
    last_err = ""
    payload: dict[str, Any] = {}
    with _issue_lock:
        for attempt in range(3):
            req = urllib.request.Request(
                url,
                data=body,
                method="POST",
                headers={"Content-Type": "application/json; charset=UTF-8"},
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", errors="replace")
                try:
                    payload = json.loads(raw)
                except ValueError:
                    raise KisSessionError(f"한투 토큰 발급 HTTP {exc.code}: {raw[:200]}") from exc
                break
            except OSError as exc:
                last_err = str(exc)
                if attempt == 2:
                    raise KisSessionError(f"한투 토큰 발급 요청 실패: {exc}") from exc
                time.sleep(1.0 * (attempt + 1))
        else:
            raise KisSessionError(last_err or "한투 토큰 발급 요청 실패")
    mark_token_issued()
    token = str(payload.get("access_token") or "").strip()
    if not token:
        raise KisSessionError(payload.get("msg") or payload.get("error_description") or "access_token 없음")
    expires = parse_expires(
        str(payload.get("access_token_token_expired") or payload.get("expires_dt") or ""),
        payload.get("expires_in"),
    )
    return token, expires


def revoke_access_token(mode: str | None = None) -> None:
    mode = mode or get_mode()
    token = get_token()
    creds = get_credentials() or (load_credentials(mode) if mode else None)
    if not token or not creds:
        return
    url = creds.host_url.rstrip("/") + "/oauth2/revokeP"
    body = json.dumps({"appkey": creds.app_key, "appsecret": creds.app_secret, "token": token}, ensure_ascii=False).encode(
        "utf-8"
    )
    try:
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json; charset=UTF-8"},
        )
        urllib.request.urlopen(req, timeout=30)
    except OSError:
        pass