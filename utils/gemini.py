"""Google Gemini generateContent 호출 — 모델 fallback, config 키 무작위 선택, 사용 한도(429) 관리.

한도 초과 처리:
  후보 모델이 모두 429(쿼터·요청 수 제한)로 실패하면 '한도 초과'로 보고 재시도 가능 시각까지 쿨다운.
  쿨다운 중 호출은 Google 에 보내지 않고 바로 QUOTA_ERROR_PREFIX 로 시작하는 오류를 돌려준다 (호출 측은 SKIP).
  재시도 시각 = 응답의 retryDelay·'retry in Ns'·Retry-After → 없으면 일일 한도는 태평양시 자정, 그 외 60초.
  한도 소진 1회당 set_quota_notifier 로 등록한 콜백(텔레그램 알림)을 한 번 부른다.
  503 과부하가 섞여 있으면 한도 초과가 아니라 일반 오류로 본다.
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta

import httpx

from utils import http_gate
from utils.google_ai_keys import configured_google_ai_api_keys, pick_google_ai_api_key

# 구형 ID(gemini-2.0-flash 등)는 신규 키에서 404 — 실패 시 아래 순서로 fallback
GEMINI_MODEL_CANDIDATES = (
    "gemini-3-flash-preview",
    "gemini-3.5-flash",
    "gemini-flash-latest",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
)
_RETRYABLE_HTTP = frozenset({404, 503, 429})
_QUOTA_HTTP = 429
_NO_KEY_MSG = "config/config.py에 google_ai_api_key 또는 google_ai_api_key_2를 설정해 주세요."
QUOTA_ERROR_PREFIX = "[LLM 한도 초과]"
QUOTA_MIN_COOLDOWN_SEC = 60.0
_RETRY_RE = re.compile(r"retry in\s+([\d.]+)\s*s", re.IGNORECASE)
_DELAY_RE = re.compile(r'"?retryDelay"?\s*:\s*"?([\d.]+)s', re.IGNORECASE)

_last_model: str | None = None
_quota_lock = threading.Lock()
_quota_until = 0.0
_quota_reason = ""
_quota_notifier: Callable[[str], None] | None = None


def last_model_used() -> str | None:
    """마지막으로 응답에 성공한 Gemini 모델 ID."""
    return _last_model


# ---------------------------------------------------------------------------
# 사용 한도
# ---------------------------------------------------------------------------


def set_quota_notifier(fn: Callable[[str], None] | None) -> None:
    """한도 소진 시 1회 호출할 콜백 (봇 시작 시 텔레그램 send_message 등록)."""
    global _quota_notifier
    _quota_notifier = fn


def is_quota_error(message: str | None) -> bool:
    return bool(message) and str(message).startswith(QUOTA_ERROR_PREFIX)


def _quota_message(until: float, reason: str) -> str:
    when = datetime.fromtimestamp(until).strftime("%m/%d %H:%M")
    return f"{QUOTA_ERROR_PREFIX} Google Gemini 사용 한도가 다 찼습니다 — {when} 까지 AI 응답은 SKIP 합니다. ({reason[:80]})"


def quota_blocked(now: float | None = None) -> str | None:
    """쿨다운 중이면 SKIP 사유 문자열, 아니면 None."""
    now = time.time() if now is None else now
    with _quota_lock:
        if now < _quota_until:
            return _quota_message(_quota_until, _quota_reason)
    return None


def _retry_after(message: str, headers: dict | None = None) -> float | None:
    for pattern in (_RETRY_RE, _DELAY_RE):
        m = pattern.search(message or "")
        if m:
            return float(m.group(1))
    raw = (headers or {}).get("retry-after") or (headers or {}).get("Retry-After")
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


def _next_daily_reset(now: float) -> float:
    """Gemini 일일 쿼터는 태평양시 자정에 초기화."""
    try:
        from zoneinfo import ZoneInfo

        pt = datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles"))
        reset = (pt + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
        return reset.timestamp()
    except Exception:
        return now + 3600


def quota_until_for(message: str, retry_sec: float | None, now: float) -> float:
    """한도 초과 응답 → 다시 시도할 시각 (epoch)."""
    if retry_sec is not None:
        return now + max(QUOTA_MIN_COOLDOWN_SEC, retry_sec)
    if "perday" in (message or "").replace(" ", "").lower():
        return _next_daily_reset(now)
    return now + QUOTA_MIN_COOLDOWN_SEC


def mark_quota_exhausted(message: str, retry_sec: float | None = None, *, now: float | None = None) -> str:
    """쿨다운 시작(이미 쿨다운 중이면 더 늦은 시각으로 연장). 새 소진일 때만 알림 콜백 호출. SKIP 사유 반환."""
    global _quota_until, _quota_reason
    now = time.time() if now is None else now
    until = quota_until_for(message, retry_sec, now)
    with _quota_lock:
        fresh = now >= _quota_until
        _quota_until = max(_quota_until, until)
        _quota_reason = message or "HTTP 429"
        text = _quota_message(_quota_until, _quota_reason)
    print(f"[gemini] {text}", flush=True)
    notifier = _quota_notifier
    if fresh and notifier is not None:
        try:
            notifier(text)
        except Exception as exc:
            print(f"[gemini] 한도 초과 알림 실패: {exc}", flush=True)
    return text


def reset_quota_state() -> None:
    """테스트·수동 복구용."""
    global _quota_until, _quota_reason
    with _quota_lock:
        _quota_until, _quota_reason = 0.0, ""


class _AttemptLog:
    """한 번의 모델 순회에서 모든 실패가 429 였는지 추적."""

    def __init__(self) -> None:
        self.tried = 0
        self.quota_hits = 0
        self.retry_sec: float | None = None
        self.quota_msg = ""

    def quota(self, message: str, headers: dict | None) -> None:
        self.tried += 1
        self.quota_hits += 1
        self.quota_msg = message
        retry = _retry_after(message, headers)
        if retry is not None:
            self.retry_sec = retry if self.retry_sec is None else min(self.retry_sec, retry)

    def other(self) -> None:
        self.tried += 1

    @property
    def all_quota(self) -> bool:
        return self.tried > 0 and self.quota_hits == self.tried


# ---------------------------------------------------------------------------
# 호출
# ---------------------------------------------------------------------------


def _gemini_generate_url(model: str) -> str:
    return (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent"
    )


def _api_error_message(response) -> str:
    try:
        data = response.json()
        err = data.get("error") or {}
        msg = err.get("message")
        if msg:
            details = err.get("details") or []
            delay = next((d.get("retryDelay") for d in details if isinstance(d, dict) and d.get("retryDelay")), None)
            return f"{msg} (retryDelay: {delay})" if delay else str(msg)
    except Exception:
        pass
    return response.text[:300] if response.text else f"HTTP {response.status_code}"


def post_gemini(body: dict, *, log_tag: str = "gemini") -> tuple[dict | None, str | None]:
    global _last_model
    if not configured_google_ai_api_keys():
        return None, _NO_KEY_MSG
    blocked = quota_blocked()
    if blocked:
        print(f"[{log_tag}] SKIP — {blocked}", flush=True)
        return None, blocked
    last_error = "사용 가능한 Gemini 모델을 찾지 못했습니다."
    log = _AttemptLog()
    for model in GEMINI_MODEL_CANDIDATES:
        api_key = pick_google_ai_api_key()
        if not api_key:
            return None, _NO_KEY_MSG
        try:
            response = http_gate.post(
                _gemini_generate_url(model),
                params={"key": api_key},
                json=body,
                timeout=90,
            )
        except Exception as exc:
            last_error = str(exc)
            log.other()
            continue

        if response.status_code in _RETRYABLE_HTTP:
            last_error = _api_error_message(response)
            print(f"[{log_tag}] 모델 {model} HTTP {response.status_code}: {last_error}", flush=True)
            if response.status_code == _QUOTA_HTTP:
                log.quota(last_error, dict(response.headers))
            else:
                log.other()
            continue

        try:
            response.raise_for_status()
        except Exception as exc:
            last_error = _api_error_message(response) or str(exc)
            log.other()
            continue

        key_hint = "key×2" if len(configured_google_ai_api_keys()) > 1 else "key×1"
        print(f"[{log_tag}] Gemini 모델 사용: {model} ({key_hint})", flush=True)
        _last_model = model
        return response.json(), None

    if log.all_quota:
        return None, mark_quota_exhausted(log.quota_msg, log.retry_sec)
    return None, f"Google AI 호출 실패: {last_error}"


async def post_gemini_async(
    body: dict,
    *,
    log_tag: str = "gemini",
    models: tuple[str, ...] = GEMINI_MODEL_CANDIDATES,
    timeout: float = 30.0,
    rounds: int = 2,
    backoff_sec: float = 3.0,
) -> tuple[dict | None, str | None]:
    """post_gemini 의 httpx 비동기판 — models 순서대로 fallback, 같은 키 선택.
    과부하(503 등)로 모든 모델이 실패하면 backoff 후 후보 목록을 rounds 회까지 다시 돈다.
    한 바퀴가 전부 429 면 재시도하지 않고 한도 초과로 처리한다."""
    global _last_model
    if not configured_google_ai_api_keys():
        return None, _NO_KEY_MSG
    blocked = quota_blocked()
    if blocked:
        print(f"[{log_tag}] SKIP — {blocked}", flush=True)
        return None, blocked
    last_error = "사용 가능한 Gemini 모델을 찾지 못했습니다."
    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in range(rounds):
            if attempt:
                await asyncio.sleep(backoff_sec * attempt)
            log = _AttemptLog()
            for model in models:
                api_key = pick_google_ai_api_key()
                if not api_key:
                    return None, _NO_KEY_MSG
                started = time.monotonic()
                try:
                    response = await client.post(_gemini_generate_url(model), params={"key": api_key}, json=body)
                except httpx.HTTPError as exc:
                    last_error = f"{model} {exc.__class__.__name__}"
                    print(
                        f"[{log_tag}] 모델 {model} 요청 실패: {exc.__class__.__name__} ({time.monotonic() - started:.1f}초)",
                        flush=True,
                    )
                    log.other()
                    continue
                elapsed = time.monotonic() - started
                if response.status_code in _RETRYABLE_HTTP:
                    last_error = _api_error_message(response)
                    print(f"[{log_tag}] 모델 {model} HTTP {response.status_code} ({elapsed:.1f}초): {last_error[:80]}", flush=True)
                    if response.status_code == _QUOTA_HTTP:
                        log.quota(last_error, dict(response.headers))
                    else:
                        log.other()
                    continue
                if response.is_error:
                    last_error = _api_error_message(response)
                    print(f"[{log_tag}] 모델 {model} HTTP {response.status_code} ({elapsed:.1f}초): {last_error[:80]}", flush=True)
                    log.other()
                    continue
                print(f"[{log_tag}] Gemini 모델 사용: {model} ({elapsed:.1f}초)", flush=True)
                _last_model = model
                return response.json(), None
            if log.all_quota:
                return None, mark_quota_exhausted(log.quota_msg, log.retry_sec)
    return None, f"Google AI 호출 실패: {last_error}"


def extract_text(payload: dict) -> tuple[str | None, str | None]:
    """generateContent 응답에서 첫 텍스트 파트를 꺼낸다."""
    try:
        candidates = payload.get("candidates") or []
        if not candidates:
            block = payload.get("promptFeedback") or {}
            return None, f"Google AI 응답 없음: {block or payload}"
        parts = candidates[0].get("content", {}).get("parts") or []
        if not parts:
            return None, "Google AI 응답 본문이 비어 있습니다."
        text = str(parts[0].get("text", "")).strip()
        if not text:
            return None, "Google AI 응답 본문이 비어 있습니다."
        return text, None
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        return None, f"Google AI 응답 파싱 실패: {exc}"


def gemini_generate_text(
    prompt: str,
    *,
    temperature: float = 0.4,
) -> tuple[str | None, str | None]:
    """Gemini에 프롬프트를 보내 일반 텍스트 응답을 받는다."""
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }
    payload, call_error = post_gemini(body)
    if call_error:
        return None, call_error
    assert payload is not None
    return extract_text(payload)
