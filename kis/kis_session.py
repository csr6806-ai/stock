"""한투 전용 세션 — utils/session.py 와 독립 (access_token · 캐시 · approval_key)."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from kis.kis_config import KisCredentials, load_credentials, validate_credentials

_lock = threading.Lock()
_mode: str | None = None
_access_token: str | None = None
_expires_at: datetime | None = None
_token_from_cache: bool = False
_approval_key: str | None = None
_creds: KisCredentials | None = None
_last_issue_at: datetime | None = None


@dataclass
class TokenCacheRow:
    access_token: str
    expires_at: str  # ISO
    issued_at: str


def _root() -> Path:
    return Path(__file__).resolve().parent.parent


def token_cache_path() -> Path:
    from utils.settings import get_kis

    rel = str(get_kis().get("token_cache_path") or "config/data/kis_token_cache.json")
    p = Path(rel)
    return p if p.is_absolute() else _root() / rel


def _load_cache_file() -> dict:
    path = token_cache_path()
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cache_file(data: dict) -> None:
    path = token_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def cache_get(mode: str) -> TokenCacheRow | None:
    raw = _load_cache_file().get(mode)
    if not isinstance(raw, dict) or not raw.get("access_token"):
        return None
    try:
        return TokenCacheRow(**{k: str(raw[k]) for k in ("access_token", "expires_at", "issued_at")})
    except (KeyError, TypeError):
        return None


def cache_put(mode: str, row: TokenCacheRow) -> None:
    data = _load_cache_file()
    data[mode] = asdict(row)
    _save_cache_file(data)


def cache_clear(mode: str | None = None) -> None:
    data = _load_cache_file()
    if mode is None:
        data = {}
    else:
        data.pop(mode, None)
    _save_cache_file(data)


def parse_expires(raw_expired: str | None, expires_in: int | float | None) -> datetime:
    if raw_expired:
        text = raw_expired.strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(text[:19], fmt)
            except ValueError:
                continue
    seconds = float(expires_in or 86_400)
    return datetime.now() + timedelta(seconds=seconds)


def token_still_valid(expires_at: datetime, *, buffer_sec: int) -> bool:
    return datetime.now() < expires_at - timedelta(seconds=buffer_sec)


def should_wait_before_issue() -> float:
    """1분당 1회 제한 회피 — 남은 대기 초."""
    from utils.settings import get_kis

    min_gap = int(get_kis().get("min_token_issue_interval_sec", 65))
    with _lock:
        if _last_issue_at is None:
            return 0.0
        elapsed = (datetime.now() - _last_issue_at).total_seconds()
        return max(0.0, min_gap - elapsed)


def activate(
    mode: str,
    *,
    access_token: str,
    expires_at: datetime,
    from_cache: bool = False,
) -> KisCredentials:
    global _mode, _access_token, _expires_at, _token_from_cache, _creds
    creds = load_credentials(mode)
    err = validate_credentials(creds)
    if err:
        raise KisSessionError(err)
    with _lock:
        _mode = mode
        _access_token = access_token
        _expires_at = expires_at
        _token_from_cache = from_cache
        _creds = creds
    return creds


class KisSessionError(Exception):
    """로그인·토큰 오류 — 텔레그램에 그대로 표시 가능한 문장."""


def get_mode() -> str | None:
    return _mode


def get_token() -> str | None:
    return _access_token


def get_expires_at() -> datetime | None:
    return _expires_at


def token_from_cache() -> bool:
    return _token_from_cache


def get_credentials() -> KisCredentials | None:
    return _creds


def get_approval_key() -> str | None:
    return _approval_key


def set_approval_key(key: str) -> None:
    global _approval_key
    _approval_key = key.strip() or None


def is_logged_in() -> bool:
    return bool(_access_token and _expires_at and datetime.now() < _expires_at)


def mark_token_issued() -> None:
    global _last_issue_at
    with _lock:
        _last_issue_at = datetime.now()


def clear_session(*, clear_cache: bool = False, mode: str | None = None) -> None:
    global _mode, _access_token, _expires_at, _token_from_cache, _approval_key, _creds
    with _lock:
        m = mode or _mode
        _mode = None
        _access_token = None
        _expires_at = None
        _token_from_cache = False
        _approval_key = None
        _creds = None
    if clear_cache and m:
        cache_clear(m)


def account_label(creds: KisCredentials | None = None) -> str:
    creds = creds or get_credentials()
    if not creds or not creds.cano:
        return "-"
    return f"{creds.cano}-{creds.acnt_prdt_cd}"