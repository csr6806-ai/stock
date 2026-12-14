"""한투 로그인 — 토큰 캐시 복원 또는 신규 발급.

키움 login 대비 보완:
  - 디스크 캐시 복원(키움은 메모리만)
  - ensure_session: 재시작·만료 직전 API 호출 시 자동 복원/재발급
  - 정기 갱신(login_renewal 스케줄과 연동, kis.auto_renewal)
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime

from kis import kis_account
from kis.kis_client import issue_access_token, revoke_access_token
from kis.kis_config import load_credentials
from kis.kis_session import (
    KisSessionError,
    TokenCacheRow,
    activate,
    cache_get,
    cache_put,
    clear_session,
    get_expires_at,
    get_mode,
    is_logged_in,
    token_still_valid,
)
from utils.settings import get_kis

_ensure_lock = threading.Lock()


@dataclass
class LoginResult:
    mode: str
    host: str
    token_new: bool
    expires_at: datetime
    balance_summary: kis_account.BalanceSummary


def _token_expired_message(exc: BaseException | str) -> bool:
    text = str(exc).lower()
    return (
        ("만료" in str(exc) and "token" in text)
        or "만료된 token" in str(exc)
        or "egw00123" in text
        or "egw00121" in text
        or "invalid token" in text
    )


def _parse_cache_expires(raw: str) -> datetime:
    return datetime.fromisoformat(raw[:19])


def _login_once(mode: str, *, force_new_token: bool, fetch_balance: bool = True) -> LoginResult:
    from kis.kis_session import cache_clear

    cfg = get_kis()
    buffer_sec = int(cfg.get("token_reissue_buffer_sec", 3600))
    cached = cache_get(mode)
    token: str
    expires: datetime
    from_cache = False
    if (
        not force_new_token
        and cached
        and token_still_valid(_parse_cache_expires(cached.expires_at), buffer_sec=buffer_sec)
    ):
        token = cached.access_token
        expires = _parse_cache_expires(cached.expires_at)
        from_cache = True
    else:
        if force_new_token:
            cache_clear(mode)
        token, expires = issue_access_token(mode)
        cache_put(
            mode,
            TokenCacheRow(
                access_token=token,
                expires_at=expires.strftime("%Y-%m-%d %H:%M:%S"),
                issued_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
    creds = activate(mode, access_token=token, expires_at=expires, from_cache=from_cache)
    if fetch_balance:
        summary = kis_account.inquire_balance_summary()
    else:
        summary = kis_account.BalanceSummary(0, 0, 0, 0, 0.0, 0)
    return LoginResult(mode, creds.host_url, not from_cache, expires, summary)


def login(mode: str, *, fetch_balance: bool = True) -> LoginResult:
    try:
        return _login_once(mode, force_new_token=False, fetch_balance=fetch_balance)
    except KisSessionError as exc:
        if not _token_expired_message(exc):
            raise
        clear_session(clear_cache=True, mode=mode)
        return _login_once(mode, force_new_token=True, fetch_balance=fetch_balance)


def resolve_renewal_mode() -> str | None:
    """정기 갱신 대상 모드. 설정/자격 없으면 None."""
    cfg = get_kis()
    if not cfg.get("auto_renewal", True):
        return None
    raw = str(cfg.get("renewal_mode") or "last").strip().lower()
    if raw == "last":
        mode = get_mode()
        if mode in ("paper", "real"):
            return mode
        # 세션 없으면 캐시가 있는 쪽 · 기본 default_mode
        for candidate in ("real", "paper"):
            if cache_get(candidate):
                return candidate
        return str(cfg.get("default_mode") or "paper")
    if raw in ("paper", "real"):
        return raw
    return None


def ensure_session(*, mode: str | None = None, force_reissue: bool = False) -> str:
    """메모리 세션이 없거나 만료 임박이면 캐시 복원/재발급. 활성 모드 문자열 반환.

    API 호출 직전·프로세스 재시작 후 첫 요청에 사용 (키움은 매 실행마다 login 필요).
    """
    cfg = get_kis()
    buffer_sec = int(cfg.get("token_reissue_buffer_sec", 3600))
    with _ensure_lock:
        active = get_mode()
        target = mode or active or str(cfg.get("default_mode") or "paper")
        if target not in ("paper", "real"):
            target = "paper"
        if force_reissue:
            login(target, fetch_balance=False)
            return target
        exp = get_expires_at()
        if is_logged_in() and active == target and exp and token_still_valid(exp, buffer_sec=buffer_sec):
            return target
        # 만료·모드 불일치·메모리 없음 → 캐시 또는 신규
        login(target, fetch_balance=False)
        return target


def format_renewal_message(result: LoginResult) -> str:
    """정기 갱신 텔레그램 요약 (키움 login 성공 메시지와 톤 맞춤)."""
    from kis.kis_session import account_label, get_credentials

    label = "모의투자" if result.mode == "paper" else "실전투자"
    token_line = "캐시 유지" if not result.token_new else f"신규 발급 · 만료 {result.expires_at:%Y-%m-%d %H:%M}"
    s = result.balance_summary
    return (
        f"한투 {label} 토큰 갱신 완료\n"
        f"* 계좌: {account_label(get_credentials())}\n"
        f"* 토큰: {token_line}\n"
        f"* D+2 예수금: {s.deposit_d2:,}원 · 보유 {s.position_count}종목"
    )


def logout() -> None:
    mode = get_mode()
    if mode:
        revoke_access_token(mode)
        clear_session(clear_cache=True, mode=mode)
    else:
        clear_session()