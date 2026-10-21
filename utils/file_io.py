"""JSON 설정 파일 읽기·쓰기 공통 유틸 — 경로별 threading.Lock · 임시 파일 → os.replace 원자적 저장.

  load_json : 파일이 없으면 default 복사본. 읽기·파싱 오류는 로그를 남기고 default 복사본.
  save_json : 같은 폴더 임시 파일(*.tmp)에 쓴 뒤 os.replace 로 교체 → 쓰는 중 중단돼도 원본 유지.
              실패하면 로그를 남기고 False.
같은 파일을 여러 스레드(텔레그램 수신 · 스케줄러 · 백그라운드 작업)가 동시에 읽고 쓰므로 경로마다 Lock 을 둔다.
G: 드라이브 동기화·백신이 파일을 잠깐 잡고 있으면 PermissionError 가 나므로 짧게 재시도한다.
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

logger = logging.getLogger("ai_stock.file_io")
_registry_lock = threading.Lock()
_locks: dict[str, threading.Lock] = {}


def path_lock(path: Path | str) -> threading.Lock:
    """같은 파일(정규화 절대경로)은 항상 같은 Lock."""
    key = os.path.normcase(os.path.abspath(path))
    with _registry_lock:
        return _locks.setdefault(key, threading.Lock())


def _fallback(default):
    return {} if default is None else copy.deepcopy(default)


def _with_retry(action):
    for wait in (*_RETRY_SEC, None):
        try:
            return action()
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def load_json(path: Path | str, default=None):
    """JSON 파일 → 객체. 없거나 읽기·파싱 오류면 default(기본 {}) 의 깊은 복사본."""
    path = Path(path)

    def _read():
        with path.open(encoding="utf-8") as f:
            return json.load(f)

    with path_lock(path):
        if not path.exists():
            return _fallback(default)
        try:
            return _with_retry(_read)
        except (OSError, ValueError) as exc:
            logger.warning("JSON 읽기 실패 (%s): %s — 기본값 사용", path, exc)
            return _fallback(default)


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
            return True
        except (OSError, TypeError, ValueError) as exc:
            logger.error("JSON 저장 실패 (%s): %s", path, exc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return False
