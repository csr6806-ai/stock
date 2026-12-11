"""관심종목(Watchlist) 영구 저장소 — config/data/watchlist.json.

  {"groups": {"기본": [{"code": "005930", "name": "삼성전자", "added_at": "2026-10-14T10:20:00"}, ...]}}
  텔레그램 watch 명령은 기본 그룹(DEFAULT_GROUP)을 쓴다. 그룹 키는 이후 여러 관심 그룹으로 늘릴 때를 위한 자리.

동시성: watch 명령(텔레그램 수신 스레드)과 watch recm·buy·sell 백그라운드 작업(별도 스레드, 작업마다 asyncio.run 으로
새 이벤트 루프)이 같은 파일을 읽고 쓴다. asyncio.Lock 은 한 이벤트 루프 안의 코루틴끼리만 막아 스레드 사이 경합을
막지 못하므로, 모든 파일 접근은 모듈 threading.RLock 안에서만 하고 임시 파일에 쓴 뒤 os.replace 로 교체한다.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from api.ka01300 import fn_ka01300
from api.ka01301 import fn_ka01301
from api.ka10001 import fn_ka10001
from utils.stock_blacklist import normalize_stk_cd
from utils.stock_lookup import lookup_stock_name, resolve_stk_cd_query

DEFAULT_GROUP = "기본"
MAX_ITEMS = 60
QUERY_INTERVAL_SEC = 0.25  # 키움 조회 TR 초당 5회 제한
_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "watchlist.json"
_lock = threading.RLock()


@dataclass
class WatchItem:
    code: str
    name: str
    added_at: str

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code


def days_since_added(item: WatchItem, *, now: datetime | None = None) -> int:
    """편입 후 경과일. added_at 누락·파싱 실패 시 0."""
    raw = str(getattr(item, "added_at", "") or "").strip()
    if not raw:
        return 0
    now = now or datetime.now()
    try:
        # ISO (2026-10-14T10:20:00) 또는 날짜만
        dt = datetime.fromisoformat(raw[:19])
    except ValueError:
        try:
            dt = datetime.strptime(raw[:10], "%Y-%m-%d")
        except ValueError:
            return 0
    return max(0, (now.date() - dt.date()).days)


@dataclass
class Quote:
    item: WatchItem
    price: int = 0
    change_pct: float | None = None
    error: str = ""


class WatchlistManager:
    def __init__(self, path: Path = _FILE) -> None:
        self.path = path

    def _load(self) -> dict[str, list[WatchItem]]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[watchlist] 파일 읽기 실패 (빈 목록으로 시작): {exc}", flush=True)
            return {}
        groups: dict[str, list[WatchItem]] = {}
        for group, rows in (raw.get("groups") or {}).items() if isinstance(raw, dict) else []:
            items = []
            for row in rows if isinstance(rows, list) else []:
                try:
                    items.append(WatchItem(normalize_stk_cd(row["code"]), str(row.get("name") or ""), str(row.get("added_at") or "")))
                except (KeyError, TypeError):
                    continue
            groups[str(group)] = items
        return groups

    def _save(self, groups: dict[str, list[WatchItem]]) -> None:
        payload = {"groups": {g: [asdict(i) for i in items] for g, items in groups.items()}}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def items(self, group: str = DEFAULT_GROUP) -> list[WatchItem]:
        with _lock:
            return list(self._load().get(group, []))

    def codes(self, group: str = DEFAULT_GROUP) -> set[str]:
        return {i.code for i in self.items(group)}

    def add(self, code: str, name: str, group: str = DEFAULT_GROUP) -> tuple[WatchItem, bool]:
        """(항목, 새로 추가됐는지). 이미 있으면 기존 항목. 한도 초과면 ValueError."""
        code = normalize_stk_cd(code)
        with _lock:
            groups = self._load()
            items = groups.setdefault(group, [])
            found = next((i for i in items if i.code == code), None)
            if found:
                return found, False
            if len(items) >= MAX_ITEMS:
                raise ValueError(f"관심종목은 최대 {MAX_ITEMS}종목까지 등록할 수 있습니다.")
            item = WatchItem(code, name, datetime.now().isoformat(timespec="seconds"))
            items.append(item)
            self._save(groups)
            return item, True

    def remove(self, code: str, group: str = DEFAULT_GROUP) -> WatchItem | None:
        code = normalize_stk_cd(code)
        with _lock:
            groups = self._load()
            items = groups.get(group, [])
            found = next((i for i in items if i.code == code), None)
            if found:
                items.remove(found)
                self._save(groups)
            return found

    def clear(self, group: str = DEFAULT_GROUP) -> int:
        with _lock:
            groups = self._load()
            removed = len(groups.get(group, []))
            if removed:
                groups[group] = []
                self._save(groups)
            return removed


manager = WatchlistManager()


# ---------------------------------------------------------------------------
# 키움 조회 (종목 확인·현재가)
# ---------------------------------------------------------------------------


def _to_int(raw) -> int:
    text = str(raw or "").replace(",", "").strip().lstrip("+-")
    try:
        return int(float(text)) if text else 0
    except ValueError:
        return 0


def _to_float(raw) -> float | None:
    text = str(raw or "").replace(",", "").replace("%", "").strip()
    try:
        return float(text) if text else None
    except ValueError:
        return None


def verify_stock(host: str, query: str) -> tuple[str, str, int] | str:
    """종목명·코드 → ka10001 로 실제 종목인지 확인. (코드, 종목명, 현재가) 또는 오류 문구."""
    code, err = resolve_stk_cd_query(query, host=host)
    if err or not code:
        return err or f"종목을 찾을 수 없습니다: {query}"
    try:
        info = fn_ka10001(host, code)
    except Exception as exc:
        return f"{query}: 종목 확인 중 오류 — {exc}"
    if info.get("return_code") not in (0, "0", None):
        return f"{query}: 유효하지 않은 종목입니다 ({info.get('return_msg', '조회 실패')})"
    name = str(info.get("stk_nm") or "").strip()
    price = _to_int(info.get("cur_prc"))
    if not name or price <= 0:
        return f"{query}({code}): 키움 시세가 없는 종목코드입니다."
    return code, name, price


# ---------------------------------------------------------------------------
# 영웅문(HTS·MTS) 관심그룹 — ka01300 그룹 목록 · ka01301 그룹 종목
# ---------------------------------------------------------------------------

_STOCK_CODE = re.compile(r"[0-9][0-9A-Z]{5}")


@dataclass
class KiwoomGroup:
    code: str  # gcod
    name: str


@dataclass
class GroupLoad:
    group: KiwoomGroup
    items: list[WatchItem] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # 주식 종목코드가 아니거나 종목명 확인 불가 (지수·업종 등)

    @property
    def source(self) -> str:
        return f"영웅문 관심그룹 '{self.group.name}'"


def _check(body: dict, what: str) -> None:
    if body.get("return_code") not in (0, "0", None) or str(body.get("rtcd") or "S").upper() == "F":
        raise RuntimeError(f"{what} 실패: {body.get('return_msg') or '처리 결과 F'}")


def kiwoom_groups(host: str) -> list[KiwoomGroup]:
    """영웅문에서 만든 국내주식 관심그룹 목록. 조회 실패면 RuntimeError."""
    body = fn_ka01300(host)
    _check(body, "관심그룹 목록 조회(ka01300)")
    return [
        KiwoomGroup(str(row.get("gcod") or "").strip(), str(row.get("name") or "").strip())
        for row in body.get("nofi") or []
        if str(row.get("gcod") or "").strip()
    ]


def find_group(groups: list[KiwoomGroup], query: str) -> KiwoomGroup | None:
    """그룹명 정확히 일치(대소문자·공백 무시) → 그룹코드 → 그룹명 부분 일치(1개일 때만)."""
    q = query.strip().casefold().replace(" ", "")
    for g in groups:
        if g.name.casefold().replace(" ", "") == q:
            return g
    for g in groups:
        if q.isdigit() and g.code.lstrip("0") == q.lstrip("0"):
            return g
    partial = [g for g in groups if q and q in g.name.casefold().replace(" ", "")]
    return partial[0] if len(partial) == 1 else None


def _stock_code(raw: str) -> str:
    value = str(raw or "").strip().split("_")[0]
    if len(value) == 7 and value[0].isalpha():
        value = value[1:]
    return value if _STOCK_CODE.fullmatch(value) else ""


NO_GROUPS_TEXT = (
    "영웅문 관심그룹이 없습니다. 영웅문에서 저장한 관심그룹이 서버에 동기화됐는지 확인해 주세요. "
    "(모의투자 로그인에서는 실계좌 관심그룹이 조회되지 않을 수 있습니다)"
)


def load_kiwoom_group(host: str, query: str) -> GroupLoad | str:
    """영웅문 관심그룹(이름 또는 그룹코드)의 종목 목록. 오류면 안내 문구."""
    try:
        groups = kiwoom_groups(host)
    except Exception as exc:
        return f"영웅문 관심그룹 조회 실패: {exc}"
    if not groups:
        return NO_GROUPS_TEXT
    group = find_group(groups, query)
    if group is None:
        names = ", ".join(f"{g.name}({g.code})" for g in groups)
        return (
            f"영웅문 관심그룹 '{query}' 을(를) 찾지 못했습니다. 키움 서버에 저장된 그룹: {names}\n"
            "영웅문에서 새로 만든 그룹은 관심종목 '서버 저장(동기화)' 후에 조회됩니다. "
            "국내주식 관심그룹만 조회되며(업종·해외 그룹 제외), 그룹 수 한도로 저장되지 않았을 수도 있습니다."
        )
    time.sleep(QUERY_INTERVAL_SEC)
    return load_group_items(host, group)


def load_all_kiwoom_groups(host: str) -> list[GroupLoad | str] | str:
    """영웅문 관심그룹 전부와 그룹별 종목. 그룹 단위 실패는 그 자리에 안내 문구, 목록 조회 실패면 안내 문구."""
    try:
        groups = kiwoom_groups(host)
    except Exception as exc:
        return f"영웅문 관심그룹 조회 실패: {exc}"
    if not groups:
        return NO_GROUPS_TEXT
    loads: list[GroupLoad | str] = []
    for group in groups:
        time.sleep(QUERY_INTERVAL_SEC)
        loads.append(load_group_items(host, group))
    return loads


def load_group_items(host: str, group: KiwoomGroup) -> GroupLoad | str:
    """그룹 하나의 종목 (ka01301). 6자리 주식 종목코드가 아니거나 종목명이 없는 항목은 skipped."""
    try:
        body = fn_ka01301(host, group.code)
        _check(body, f"관심그룹 '{group.name}' 종목 조회(ka01301)")
    except Exception as exc:
        return str(exc)
    load = GroupLoad(group)
    seen: set[str] = set()
    now = datetime.now().isoformat(timespec="seconds")
    for row in body.get("nofj") or []:
        raw = str(row.get("cod2") or "").strip()
        code = _stock_code(raw)
        if not code:
            if raw:
                load.skipped.append(raw)
            continue
        if code in seen:
            continue
        seen.add(code)
        name = lookup_stock_name(code, host=host)
        if not name:
            load.skipped.append(code)
            continue
        load.items.append(WatchItem(code, name, now))
    return load


def import_kiwoom_group(host: str, query: str, group: str = DEFAULT_GROUP) -> tuple[GroupLoad, list[WatchItem], int] | str:
    """영웅문 관심그룹 종목을 로컬 관심종목에 합침. (불러온 그룹, 새로 추가된 종목, 이미 있던 종목 수)."""
    load = load_kiwoom_group(host, query)
    if isinstance(load, str):
        return load
    added: list[WatchItem] = []
    existing = 0
    for item in load.items:
        try:
            saved, new = manager.add(item.code, item.name, group)
        except ValueError as exc:
            load.skipped.append(f"{item.label} ({exc})")
            continue
        if new:
            added.append(saved)
        else:
            existing += 1
    return load, added, existing


def quote_items(host: str, items: list[WatchItem]) -> list[Quote]:
    """종목별 ka10001 현재가·등락률 (종목 사이 QUERY_INTERVAL_SEC)."""
    out = []
    for idx, item in enumerate(items):
        if idx:
            time.sleep(QUERY_INTERVAL_SEC)
        q = Quote(item)
        try:
            info = fn_ka10001(host, item.code)
            if info.get("return_code") not in (0, "0", None):
                q.error = str(info.get("return_msg") or "조회 실패")
            else:
                q.price = _to_int(info.get("cur_prc"))
                q.change_pct = _to_float(info.get("flu_rt"))
        except Exception as exc:
            q.error = str(exc)
        out.append(q)
    return out
