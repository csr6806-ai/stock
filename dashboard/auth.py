"""Dashboard session auth — PBKDF2 password verify + signed HttpOnly cookie."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

COOKIE_NAME = "ai_stock_dash_session"
SESSION_MAX_AGE = 60 * 60 * 12  # 12h
_LOGIN_WINDOW = 60.0
_LOGIN_MAX_FAILS = 5
_fail_log: dict[str, deque[float]] = defaultdict(deque)


def _cfg_get(name: str, default: Any = None) -> Any:
    try:
        import config.config as cfg  # type: ignore

        return getattr(cfg, name, default)
    except Exception:
        return default


def dashboard_username() -> str:
    env = os.environ.get("DASHBOARD_USERNAME", "").strip()
    if env:
        return env
    return str(_cfg_get("dashboard_username", "") or "").strip()


def dashboard_password_hash() -> str:
    env = os.environ.get("DASHBOARD_PASSWORD_HASH", "").strip()
    if env:
        return env
    return str(_cfg_get("dashboard_password_hash", "") or "").strip()


def dashboard_secret_key() -> str:
    env = os.environ.get("DASHBOARD_SECRET_KEY", "").strip()
    if env:
        return env
    key = str(_cfg_get("dashboard_secret_key", "") or "").strip()
    if key:
        return key
    # ephemeral fallback — sessions invalidate on restart
    return "dev-insecure-" + secrets.token_hex(16)


def hash_password(password: str, *, salt: bytes | None = None, iterations: int = 200_000) -> str:
    """Return `pbkdf2_sha256$iterations$salt_hex$hash_hex`."""
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    stored = (stored or "").strip()
    if not stored or not password:
        return False
    try:
        algo, iter_s, salt_hex, hash_hex = stored.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, TypeError):
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(digest, expected)


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(dashboard_secret_key(), salt="ai-stock-dashboard-v1")


def issue_session_token(username: str) -> str:
    return _serializer().dumps({"u": username, "iat": int(time.time())})


def read_session_token(token: str | None) -> str | None:
    if not token:
        return None
    try:
        data = _serializer().loads(token, max_age=SESSION_MAX_AGE)
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    user = str(data.get("u") or "").strip()
    return user or None


def auth_configured() -> bool:
    return bool(dashboard_username() and dashboard_password_hash())


def check_credentials(username: str, password: str) -> bool:
    expected_user = dashboard_username()
    expected_hash = dashboard_password_hash()
    if not expected_user or not expected_hash:
        return False
    if not hmac.compare_digest(username.strip(), expected_user):
        # still verify password shape to keep timing similar
        verify_password(password, expected_hash)
        return False
    return verify_password(password, expected_hash)


def login_rate_limited(ip: str) -> bool:
    now = time.monotonic()
    q = _fail_log[ip or "unknown"]
    while q and now - q[0] > _LOGIN_WINDOW:
        q.popleft()
    return len(q) >= _LOGIN_MAX_FAILS


def record_login_failure(ip: str) -> None:
    now = time.monotonic()
    q = _fail_log[ip or "unknown"]
    while q and now - q[0] > _LOGIN_WINDOW:
        q.popleft()
    q.append(now)


def clear_login_failures(ip: str) -> None:
    _fail_log.pop(ip or "unknown", None)
