"""미국 관심종목 로컬 저장소 — config/data/us_watchlist.json.

  {"items": [{"code": "NVDA", "name": "엔비디아", "stex_tp": "ND", "added_at": "..."}, ...]}
국내 watchlist.json 과 파일·로직을 섞지 않는다.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_STEX = "ND"  # NASDAQ
STEX_LABELS = {"ND": "NASDAQ", "NY": "NYSE", "NA": "AMEX"}
STEX_ORDER = ("ND", "NY", "NA")
MAX_ITEMS = 60
QUERY_INTERVAL_SEC = 0.3
_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "us_watchlist.json"
_lock = threading.RLock()


@dataclass
class UsItem:
    code: str  # 티커 (대문자)
    name: str
    stex_tp: str  # ND / NY / NA
    added_at: str

    @property
    def label(self) -> str:
        exch = STEX_LABELS.get(self.stex_tp, self.stex_tp)
        return f"{self.name or self.code}({self.code}/{exch})"


class UsWatchlistManager:
    def __init__(self, path: Path = _FILE) -> None:
        self.path = path

    def _load(self) -> list[UsItem]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[us_watchlist] 읽기 실패: {exc}", flush=True)
            return []
        items: list[UsItem] = []
        for row in raw.get("items") or []:
            if not isinstance(row, dict) or not row.get("code"):
                continue
            stex = str(row.get("stex_tp") or DEFAULT_STEX).upper()
            if stex not in STEX_LABELS:
                stex = DEFAULT_STEX
            items.append(
                UsItem(
                    str(row["code"]).upper().strip(),
                    str(row.get("name") or ""),
                    stex,
                    str(row.get("added_at") or ""),
                )
            )
        return items

    def _save(self, items: list[UsItem]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"items": [asdict(i) for i in items]}, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def items(self) -> list[UsItem]:
        with _lock:
            return list(self._load())

    def add(self, code: str, name: str, stex_tp: str) -> tuple[UsItem, bool]:
        code = code.upper().strip()
        stex_tp = stex_tp.upper().strip()
        if stex_tp not in STEX_LABELS:
            raise ValueError(f"거래소는 ND(NASDAQ)·NY(NYSE)·NA(AMEX) 중 하나여야 합니다: {stex_tp}")
        with _lock:
            items = self._load()
            found = next((i for i in items if i.code == code), None)
            if found:
                return found, False
            if len(items) >= MAX_ITEMS:
                raise ValueError(f"미국 관심종목은 최대 {MAX_ITEMS}개입니다.")
            item = UsItem(code, name, stex_tp, datetime.now().isoformat(timespec="seconds"))
            items.append(item)
            self._save(items)
            return item, True

    def remove(self, code: str) -> UsItem | None:
        code = code.upper().strip()
        with _lock:
            items = self._load()
            keep = [i for i in items if i.code != code]
            gone = next((i for i in items if i.code == code), None)
            if gone:
                self._save(keep)
            return gone

    def clear(self) -> int:
        with _lock:
            n = len(self._load())
            self._save([])
            return n


manager = UsWatchlistManager()
