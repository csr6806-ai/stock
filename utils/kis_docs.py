"""kis_docs/ 매니페스트 조회 — 에이전트·kis 패키지 공용."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_DOCS = _ROOT / "kis_docs"


@lru_cache(maxsize=1)
def manifest() -> list[dict]:
    path = _DOCS / "manifest.json"
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def implemented() -> list[dict]:
    path = _DOCS / "implemented.json"
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("apis") or []


def find_by_sheet(sheet_name: str) -> dict | None:
    for row in manifest():
        if row.get("sheet") == sheet_name or row.get("api_name") == sheet_name:
            return row
    return None


def find_by_api_id(api_id: str) -> dict | None:
    for row in manifest():
        if row.get("api_id") == api_id:
            return row
    return None


def doc_path_for_sheet(sheet_name: str) -> Path | None:
    row = find_by_sheet(sheet_name)
    if not row:
        return None
    rel = row.get("doc_file") or f"apis/{sheet_name}.md"
    path = _DOCS / rel
    return path if path.is_file() else None


def tr_ids_from_manifest(sheet_name: str) -> tuple[str, str]:
    """(실전 tr_id, 모의 tr_id). 없으면 빈 문자열."""
    row = find_by_sheet(sheet_name)
    if not row:
        return "", ""
    return str(row.get("tr_real") or "").strip(), str(row.get("tr_paper") or "").strip()