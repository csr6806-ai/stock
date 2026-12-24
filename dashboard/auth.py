"""Dashboard session auth — PBKDF2 password verify + signed HttpOnly cookie."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

COOKIE_NAME = "ai_stock_dash_session"
SESSION_MAX_AGE = 60 * 60 * 12  # 12h
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 128
_LOGIN_WINDOW = 60.0
_LOGIN_MAX_FAILS = 5
_fail_log: dict[str, deque[float]] = defaultdict(deque)
_ROOT = Path(__file__).resolve().parent.parent
_KST = ZoneInfo("Asia/Seoul")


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


def auth_override_path() -> Path:
    env = os.environ.get("DASHBOARD_AUTH_PATH", "").strip()
    if env:
        return Path(env)
    return _ROOT / "config" / "data" / "dashboard_auth.json"


def _override_password_hash() -> str:
    path = auth_override_path()
    if not path.is_file():
        return ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return ""
    if not isinstance(raw, dict):
        return ""
    stored = str(raw.get("password_hash") or "").strip()
    if stored.startswith("pbkdf2_sha256$"):
        return stored
    return ""


def dashboard_password_hash() -> str:
    override = _override_password_hash()
    if override:
        return override
    env = os.environ.get("DASHBOARD_PASSWORD_HASH", "").strip()
    if env:
        return env
    return str(_cfg_get("dashboard_password_hash", "") or "").strip()


def password_stamp() -> str:
    stored = dashboard_password_hash()
    if not stored:
        return ""
    return hashlib.sha256(stored.encode("utf-8")).hexdigest()[:16]


def validate_new_password(new_password: str, confirm: str, current_password: str) -> str:
    new_password = new_password or ""
    confirm = confirm or ""
    if not new_password or not confirm:
        return "새 비밀번호를 입력해 주세요."
    if new_password != confirm:
        return "새 비밀번호가 서로 다릅니다."
    if len(new_password) < MIN_PASSWORD_LEN:
        return f"새 비밀번호는 {MIN_PASSWORD_LEN}자 이상이어야 합니다."
    if len(new_password) > MAX_PASSWORD_LEN:
        return "새 비밀번호가 너무 깁니다."
    if new_password == (current_password or ""):
        return "새 비밀번호는 현재 비밀번호와 달라야 합니다."
    return ""


def change_dashboard_password(
    username: str,
    current_password: str,
    new_password: str,
    confirm: str,
) -> tuple[bool, str]:
    """현재 비밀번호 확인 후 해시만 런타임 파일에 저장. 평문은 남기지 않는다."""
    if not check_credentials(username, current_password):
        return False, "현재 비밀번호가 올바르지 않습니다."
    err = validate_new_password(new_password, confirm, current_password)
    if err:
        return False, err
    path = auth_override_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "password_hash": hash_password(new_password),
            "updated_at": datetime.now(_KST).isoformat(timespec="seconds"),
        }
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError:
        return False, "비밀번호를 저장하지 못했습니다."
    return True, "비밀번호가 변경되었습니다."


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
    return _serializer().dumps({"u": username, "iat": int(time.time()), "p": password_stamp()})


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
    if not user:
        return None
    stamp = str(data.get("p") or "")
    current = password_stamp()
    if stamp:
        if not current or not hmac.compare_digest(stamp, current):
            return None
    elif _override_password_hash():
        # 비밀번호를 화면에서 바꾼 뒤에는 예전 세션을 끊는다.
        return None
    return user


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
