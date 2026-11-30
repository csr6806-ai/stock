"""조건검색식 번호 → 이름 (텔레그램 표시용).

ka10171(조건검색 목록) 결과를 CACHE_TTL_SEC 동안 메모리에 두고, 마지막으로 받은 목록은 config/data/condition_names.json 에
보관해 로그인 전·조회 실패 때도 이름을 보여 준다. 끝내 이름을 모르면 '조건식 N번'.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

NAMES_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "condition_names.json"
CACHE_TTL_SEC = 600
RETRY_SEC = 60  # 조회 실패 후 다시 시도할 때까지

_lock = threading.Lock()
_cache: dict[str, str] = {}
_expires_at = 0.0


def _load_file() -> dict[str, str]:
    try:
        raw = json.loads(NAMES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def _save_file(names: dict[str, str]) -> None:
    try:
        NAMES_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = NAMES_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(names, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(NAMES_FILE)
    except OSError as exc:
        print(f"[condition_names] 저장 실패: {exc}", flush=True)


def _store_names_unlocked(names: dict[str, str]) -> None:
    global _cache, _expires_at
    _cache = dict(names)
    _expires_at = time.monotonic() + CACHE_TTL_SEC
    _save_file(names)


def apply_fetched(names: dict[str, str]) -> None:
    """ka10171 직후 캐시·파일 즉시 반영 (recmtotal 등 조건 조회와 이름 불일치 방지)."""
    if not names:
        return
    with _lock:
        _store_names_unlocked(names)


def _fetch() -> dict[str, str]:
    from utils import session

    if not session.get_token() or not session.get_socket_url():
        return {}
    try:
        from api.ka10171 import fn_ka10171, parse_condition_entries

        result = fn_ka10171()
    except Exception as exc:
        print(f"[condition_names] 조건식 목록 조회 실패: {exc}", flush=True)
        return {}
    if str(result.get("return_code")) not in ("0", "0.0"):
        return {}
    return {seq.strip(): name.strip() for seq, name in parse_condition_entries(result) if seq.strip() and name.strip()}


def condition_names(*, refresh: bool = False) -> dict[str, str]:
    """{번호: 이름}. 캐시 → ka10171 → 저장 파일 순."""
    global _cache, _expires_at
    with _lock:
        if _cache and not refresh and time.monotonic() < _expires_at:
            return dict(_cache)
    names = _fetch()
    with _lock:
        if names:
            _store_names_unlocked(names)
        else:
            _cache = _cache or _load_file()
            _expires_at = time.monotonic() + RETRY_SEC
        return dict(_cache)


def condition_name(cond_seq) -> str:
    """번호 → 이름. 모르면 빈 문자열."""
    return condition_names().get(str(cond_seq).strip(), "")


def condition_label(cond_seq, name: str = "") -> str:
    """텔레그램 표시용 '조건식 {이름}'. name 을 이미 알면 조회하지 않는다. 숫자가 아닌 대상(관심종목 등)은 그대로."""
    seq = str(cond_seq).strip()
    if not seq.isdigit():
        return name or seq
    name = (name or condition_name(seq)).strip()
    return f"조건식 {name}" if name else f"조건식 {seq}번"
