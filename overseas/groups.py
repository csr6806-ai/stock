"""영웅문 Global 미국 관심그룹 조회·가져오기 (국내 ka01300/ka01301 대체)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from api.usa20200 import fn_usa20200
from api.usa20201 import fn_usa20201
from overseas.quotes import resolve_ticker
from overseas.watchlist import QUERY_INTERVAL_SEC, UsItem, manager as watchlist


@dataclass
class UsGroup:
    code: str
    name: str


@dataclass
class UsGroupLoad:
    group: UsGroup
    items: list[UsItem] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def source(self) -> str:
        return f"영웅문 미국 관심그룹 '{self.group.name}'"


def _check(body: dict, what: str) -> None:
    if body.get("return_code") not in (0, "0", None):
        raise RuntimeError(f"{what}: {body.get('return_msg') or '실패'}")
    if str(body.get("rtcd") or "S").upper() == "F":
        raise RuntimeError(f"{what}: 처리 실패(rtcd=F)")


def list_groups(host: str) -> list[UsGroup]:
    body = fn_usa20200(host)
    _check(body, "미국 관심그룹 목록(usa20200)")
    return [
        UsGroup(str(r.get("gcod") or "").strip(), str(r.get("name") or "").strip())
        for r in body.get("nofi") or []
        if str(r.get("gcod") or "").strip()
    ]


def find_group(groups: list[UsGroup], query: str) -> UsGroup | None:
    """그룹명(대소문자·공백 무시) → 그룹코드 → 유일한 부분 일치."""
    raw = query.strip()
    q = raw.casefold().replace(" ", "")
    if not q:
        return None
    for g in groups:
        if g.name.casefold().replace(" ", "") == q or g.code == raw:
            return g
    partial = [g for g in groups if q in g.name.casefold().replace(" ", "")]
    return partial[0] if len(partial) == 1 else None


def load_group_items(host: str, group: UsGroup) -> UsGroupLoad:
    body = fn_usa20201(host, group.code)
    _check(body, f"미국 관심그룹 '{group.name}'(usa20201)")
    load = UsGroupLoad(group)
    seen: set[str] = set()
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    for row in body.get("nofj") or []:
        code = str(row.get("cod2") or "").strip().upper()
        stex = str(row.get("stex_tp") or "").strip().upper()
        if not code:
            continue
        if code in seen:
            continue
        seen.add(code)
        if stex not in ("ND", "NY", "NA"):
            load.skipped.append(f"{code}: 거래소 미확인")
            continue
        load.items.append(UsItem(code, code, stex, now))
    return load


def load_group(host: str, query: str) -> UsGroupLoad | str:
    try:
        groups = list_groups(host)
    except Exception as exc:
        return f"미국 관심그룹 조회 실패: {exc}"
    if not groups:
        return (
            "미국 관심그룹이 없습니다. 영웅문 Global 에서 관심그룹을 만들고 서버 저장 후 다시 시도하세요."
        )
    group = find_group(groups, query)
    if group is None:
        names = ", ".join(f"{g.name}({g.code})" for g in groups)
        return f"미국 관심그룹 '{query}' 을(를) 찾지 못했습니다. 목록: {names}"
    time.sleep(QUERY_INTERVAL_SEC)
    try:
        return load_group_items(host, group)
    except Exception as exc:
        return str(exc)


def import_group(host: str, query: str) -> str | tuple[list[UsItem], UsGroupLoad]:
    """그룹 종목을 로컬 us_watchlist 에 합침. 종목명은 시세 조회로 채움(실패해도 티커로 등록)."""
    load = load_group(host, query)
    if isinstance(load, str):
        return load
    added: list[UsItem] = []
    for idx, item in enumerate(load.items):
        if idx:
            time.sleep(QUERY_INTERVAL_SEC)
        name = item.name
        resolved = resolve_ticker(host, item.code, item.stex_tp)
        if not isinstance(resolved, str) and resolved.name:
            name = resolved.name
        try:
            saved, is_new = watchlist.add(item.code, name, item.stex_tp)
        except ValueError as exc:
            load.skipped.append(f"{item.code}: {exc}")
            continue
        if is_new:
            added.append(saved)
    return added, load
