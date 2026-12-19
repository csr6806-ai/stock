"""Google Drive 읽기 — 텔레그램 `드라이브적용`이 dev_prompts 폴더를 조회할 때 사용.

인증은 config/config.py 만 사용한다 (값은 로그·텔레그램에 출력하지 않음).
  - google_drive_service_account_file: 서비스 계정 JSON 경로. 폴더를 그 계정 이메일에 공유해야 한다.
  - 또는 google_drive_client_id / google_drive_client_secret / google_drive_refresh_token
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_DRIVE = "https://www.googleapis.com/drive/v3"
_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
DEFAULT_FOLDER_ID = "1altw8Xoh-NFBBrO7n1mwcN_diSg77GpO"

_token_cache: dict[str, object] = {"access_token": "", "exp": 0.0}


class DriveAuthError(RuntimeError):
    """Drive 인증 정보가 없거나 토큰 발급에 실패."""


def _cfg_attr(name: str, default: str = "") -> str:
    try:
        from config import config as cfg
    except Exception:
        return default
    return str(getattr(cfg, name, default) or default).strip()


def credentials_ready() -> bool:
    if _service_account_path():
        return True
    return bool(
        _cfg_attr("google_drive_client_id")
        and _cfg_attr("google_drive_client_secret")
        and _cfg_attr("google_drive_refresh_token")
    )


def auth_help() -> str:
    return (
        "Drive 인증이 없습니다. config/config.py 에 아래 중 하나를 넣고 봇을 재시작하세요.\n"
        "* google_drive_service_account_file = 서비스 계정 JSON 경로\n"
        "  (Drive dev_prompts 폴더를 그 서비스 계정 이메일에 공유)\n"
        "* 또는 google_drive_client_id · google_drive_client_secret · google_drive_refresh_token"
    )


def _service_account_path() -> Path | None:
    raw = _cfg_attr("google_drive_service_account_file")
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = _ROOT / path
    return path if path.is_file() else None


def _http_json(url: str, *, data: bytes | None = None, headers: dict | None = None, timeout: float = 30) -> dict:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:240]
        raise DriveAuthError(f"Drive HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise DriveAuthError(f"Drive 연결 실패: {exc.reason}") from exc
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DriveAuthError("Drive 응답이 JSON이 아닙니다.") from exc
    return parsed if isinstance(parsed, dict) else {}


def _http_text(url: str, *, headers: dict | None = None, timeout: float = 30) -> str:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:240]
        raise DriveAuthError(f"Drive HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise DriveAuthError(f"Drive 연결 실패: {exc.reason}") from exc


def _service_account_assertion(info: dict) -> str:
    try:
        import jwt
    except ImportError as exc:
        raise DriveAuthError("서비스 계정 인증에 PyJWT 가 필요합니다. pip install PyJWT cryptography") from exc
    now = int(time.time())
    payload = {
        "iss": info.get("client_email"),
        "scope": _SCOPE,
        "aud": _TOKEN_URL,
        "iat": now,
        "exp": now + 3600,
    }
    token = jwt.encode(payload, info.get("private_key") or "", algorithm="RS256")
    return token.decode("utf-8") if isinstance(token, bytes) else str(token)


def _fetch_access_token() -> str:
    now = time.time()
    cached = str(_token_cache.get("access_token") or "")
    exp = float(_token_cache.get("exp") or 0)
    if cached and now < exp - 60:
        return cached

    sa_path = _service_account_path()
    if sa_path:
        try:
            info = json.loads(sa_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DriveAuthError("서비스 계정 JSON을 읽지 못했습니다.") from exc
        body = urllib.parse.urlencode(
            {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": _service_account_assertion(info),
            }
        ).encode("utf-8")
    elif credentials_ready():
        body = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "client_id": _cfg_attr("google_drive_client_id"),
                "client_secret": _cfg_attr("google_drive_client_secret"),
                "refresh_token": _cfg_attr("google_drive_refresh_token"),
            }
        ).encode("utf-8")
    else:
        raise DriveAuthError(auth_help())

    parsed = _http_json(
        _TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    token = str(parsed.get("access_token") or "")
    if not token:
        raise DriveAuthError("Drive 액세스 토큰을 받지 못했습니다.")
    _token_cache["access_token"] = token
    _token_cache["exp"] = now + float(parsed.get("expires_in") or 3500)
    return token


def _auth_header() -> dict[str, str]:
    return {"Authorization": f"Bearer {_fetch_access_token()}"}


def list_folder(folder_id: str = DEFAULT_FOLDER_ID) -> list[dict]:
    """폴더 안 파일 목록. trashed 제외."""
    out: list[dict] = []
    page = ""
    while True:
        query = urllib.parse.urlencode(
            {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken,files(id,name,mimeType,modifiedTime,createdTime)",
                "pageSize": "100",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                **({"pageToken": page} if page else {}),
            }
        )
        parsed = _http_json(f"{_DRIVE}/files?{query}", headers=_auth_header())
        for item in parsed.get("files") or []:
            if isinstance(item, dict) and item.get("id") and item.get("name"):
                out.append(item)
        page = str(parsed.get("nextPageToken") or "")
        if not page:
            break
    return out


def download_text(file_id: str, mime_type: str = "") -> str:
    """md·텍스트는 원문, Google Docs 는 plain text 로 받는다."""
    headers = _auth_header()
    mime = (mime_type or "").strip()
    if mime == "application/vnd.google-apps.document":
        query = urllib.parse.urlencode({"mimeType": "text/plain"})
        return _http_text(f"{_DRIVE}/files/{file_id}/export?{query}", headers=headers)
    query = urllib.parse.urlencode({"alt": "media", "supportsAllDrives": "true"})
    return _http_text(f"{_DRIVE}/files/{file_id}?{query}", headers=headers)
