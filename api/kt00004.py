"""계좌평가현황요청 TR(kt00004).

자동 손절(3초)·보유 감시(10초)·잔고 캐시·리포트 등 여러 스레드가 같은 계좌를 따로 조회하면 키움이 kt00004 를
429(1700 허용된 API 요청 개수 초과)로 거부한다. 그래서 모든 호출을 여기서 묶는다:
  - 같은 요청(호스트·모드·계좌·조회 구분)의 성공 응답은 CACHE_SEC 동안 재사용 (동시에 들어온 호출은 1건만 전송)
  - 실제 전송 사이 최소 MIN_GAP_SEC 간격
  - 주문 접수 직후 invalidate_kt00004() 로 캐시를 비워 다음 조회는 새로 받는다 (trade_log.register_order)
"""

from __future__ import annotations

import threading
import time

from utils import http_gate
from utils.session import get_token, get_trading_mode

CACHE_SEC = 2.0
MIN_GAP_SEC = 1.0

_lock = threading.Lock()
_cache: dict[tuple, tuple[float, dict]] = {}  # key → (monotonic 수신 시각, 응답)
_last_sent = 0.0


def _request(host: str, token: str, acnt_no: str, inqr_gbcd: str, qry_tp: str) -> dict:
    url = f"{host}/api/dostk/acnt"
    headers = {
        "Content-Type": "application/json;charset=UTF-8",
        "authorization": f"Bearer {token}",
        "api-id": "kt00004",
    }

    data = {
        "acnt_no": acnt_no,
        "inqr_gbcd": inqr_gbcd,
        "qry_tp": qry_tp,
        "dmst_stex_tp": "KRX",
    }

    response = http_gate.post(url, headers=headers, json=data, timeout=10)
    response.raise_for_status()
    return response.json()


def fn_kt00004(
    host: str, acnt_no: str, inqr_gbcd: str = "1", qry_tp: str = "1", *, max_age: float = CACHE_SEC
) -> dict:
    """계좌평가현황요청 TR(kt00004) 호출. max_age 초 안의 성공 응답이 있으면 재사용 (0 이면 항상 새로 조회)."""
    global _last_sent
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    key = (host, mode, acnt_no, inqr_gbcd, qry_tp)
    with _lock:
        hit = _cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < max_age:
            return hit[1]
        wait = MIN_GAP_SEC - (time.monotonic() - _last_sent)
        if wait > 0:
            time.sleep(wait)
        try:
            result = _request(host, token, acnt_no, inqr_gbcd, qry_tp)
        finally:
            _last_sent = time.monotonic()
        if result.get("return_code") in (0, "0", None):
            _cache[key] = (_last_sent, result)
        return result


def invalidate_kt00004() -> None:
    """주문 접수 직후 호출 — 다음 조회는 캐시 없이 새로 받는다."""
    with _lock:
        _cache.clear()
