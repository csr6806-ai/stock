"""JSON 설정 파일 읽기·쓰기 공통 유틸 — 경로별 threading.Lock · 임시 파일 → os.replace 원자적 저장.

  load_json      : 파일 → 객체. 정상으로 읽은 값은 경로별로 기억해 둔다 (마지막 정상 값).
                   읽기·파싱 오류 또는 폴더(드라이브)째 접근 불가면 → 마지막 정상 값, 없으면 default 복사본.
                   폴더는 있는데 파일만 없으면 (정말 없는 파일) → default 복사본.
  save_json      : 같은 폴더 임시 파일(*.tmp)에 쓴 뒤 os.replace 로 교체 → 쓰는 중 중단돼도 원본 유지. 실패하면 로그 후 False.
  bootstrap_json : 파일이 없고 폴더는 있을 때만 기본값으로 만든다 (드라이브가 끊긴 순간 '파일 없음' 으로 착각해 덮어쓰지 않게).
같은 파일을 여러 스레드(텔레그램 수신 · 스케줄러 · 백그라운드 작업)가 동시에 읽고 쓰므로 경로마다 Lock 을 둔다.
G: 드라이브(Google Drive) 동기화·백신이 파일을 잠깐 잡으면 PermissionError → 짧게 재시도.
드라이브 연결이 잠깐 끊기면(WinError 3) 마지막 정상 값으로 계속 동작하고, 같은 경로의 경고는 _LOG_EVERY_SEC 에 한 번만 남긴다.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from pathlib import Path

_RETRY_SEC = (0.05, 0.2, 0.5)
_LOG_EVERY_SEC = 60.0

logger = logging.getLogger("ai_stock.file_io")
_registry_lock = threading.Lock()
_locks: dict[str, threading.Lock] = {}
_last_good: dict[str, object] = {}
_last_log: dict[tuple[str, str], float] = {}


def _key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(path))


def path_lock(path: Path | str) -> threading.Lock:
    """같은 파일(정규화 절대경로)은 항상 같은 Lock."""
    with _registry_lock:
        return _locks.setdefault(_key(path), threading.Lock())


def _fallback(default):
    return {} if default is None else copy.deepcopy(default)


def _log(level: int, path: Path, kind: str, msg: str, *args) -> None:
    """같은 경로·종류의 로그는 _LOG_EVERY_SEC 에 한 번 (드라이브 끊김 동안 초당 수십 줄 방지)."""
    now = time.monotonic()
    tag = (_key(path), kind)
    if now - _last_log.get(tag, -_LOG_EVERY_SEC) >= _LOG_EVERY_SEC:
        _last_log[tag] = now
        logger.log(level, msg, *args)


def _with_retry(action):
    for wait in (*_RETRY_SEC, None):
        try:
            return action()
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def _stale_or_default(path: Path, default, reason: str):
    cached = _last_good.get(_key(path))
    if cached is not None:
        _log(logging.WARNING, path, "stale", "JSON 읽기 불가 (%s): %s — 마지막 정상 값 사용", path, reason)
        return copy.deepcopy(cached)
    _log(logging.WARNING, path, "default", "JSON 읽기 실패 (%s): %s — 기본값 사용", path, reason)
    return _fallback(default)


def load_json(path: Path | str, default=None):
    """JSON 파일 → 객체. 읽기 실패·드라이브 접근 불가면 마지막 정상 값(없으면 default), 파일만 없으면 default."""
    path = Path(path)

    def _read():
        with path.open(encoding="utf-8") as f:
            return json.load(f)

    with path_lock(path):
        if not path.exists():
            if not path.parent.is_dir():
                return _stale_or_default(path, default, "폴더·드라이브 접근 불가")
            return _fallback(default)
        try:
            data = _with_retry(_read)
        except (OSError, ValueError) as exc:
            return _stale_or_default(path, default, str(exc))
        _last_good[_key(path)] = copy.deepcopy(data)
        return data


def save_json(path: Path | str, data) -> bool:
    """임시 파일에 쓰고 os.replace 로 교체. 성공 True, 실패 시 로그 후 False (원본 파일은 그대로)."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}.tmp")

    def _write() -> None:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)

    with path_lock(path):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _with_retry(_write)
            _last_good[_key(path)] = copy.deepcopy(data)
            return True
        except (OSError, TypeError, ValueError) as exc:
            _log(logging.ERROR, path, "save", "JSON 저장 실패 (%s): %s", path, exc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return False


def bootstrap_json(path: Path | str, default) -> bool:
    """파일이 없고 상위 폴더가 실제로 있을 때만 default 로 만든다. 만들었으면 True.
    드라이브가 끊겨 exists() 가 False 인 순간에는 아무것도 쓰지 않는다 (기존 설정 덮어쓰기 방지)."""
    path = Path(path)
    with path_lock(path):
        if path.exists() or not path.parent.is_dir():
            return False
    return save_json(path, default)
