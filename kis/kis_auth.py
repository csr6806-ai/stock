"""한투 로그인 — 토큰 캐시 복원 또는 신규 발급."""

from __future__ import annotations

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
    token_still_valid,
)
from utils.settings import get_kis


@dataclass
class LoginResult:
    mode: str
    host: str
    token_new: bool
    expires_at: datetime
    balance_summary: kis_account.BalanceSummary


def _token_expired_message(exc: BaseException) -> bool:
    text = str(exc)
    return ("만료" in text and "token" in text.lower()) or "만료된 token" in text


def _login_once(mode: str, *, force_new_token: bool) -> LoginResult:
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
        and token_still_valid(datetime.fromisoformat(cached.expires_at[:19]), buffer_sec=buffer_sec)
    ):
        token = cached.access_token
        expires = datetime.fromisoformat(cached.expires_at[:19])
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
    summary = kis_account.inquire_balance_summary()
    return LoginResult(mode, creds.host_url, not from_cache, expires, summary)


def login(mode: str) -> LoginResult:
    try:
        return _login_once(mode, force_new_token=False)
    except KisSessionError as exc:
        if not _token_expired_message(exc):
            raise
        clear_session(clear_cache=True, mode=mode)
        return _login_once(mode, force_new_token=True)


def logout() -> None:
    from kis.kis_session import get_mode

    mode = get_mode()
    if mode:
        revoke_access_token(mode)
        clear_session(clear_cache=True, mode=mode)
    else:
        clear_session()