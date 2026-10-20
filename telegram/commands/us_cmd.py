"""us 명령 — 미국(해외) 주식 관심종목·시세·스크리닝·추천 (국내 watch 와 분리).

  us watch add {티커} [ND|NY|NA]   로컬 등록 (거래소 생략 시 ND→NY→NA 조회)
  us watch del {티커}[, …]
  us watch list [그룹명]           로컬 또는 영웅문 미국 관심그룹 종목·현재가
  us watch clear
  us watch groups                  영웅문 Global 미국 관심그룹 목록
  us watch group {그룹명}          그룹 종목·현재가 (= list {그룹명})
  us watch import {그룹명}         그룹 → 로컬 us_watchlist
  us watch quote [티커|그룹명]     현재가 (생략 시 로컬 전체)
  us watch recm [그룹명] [news]    조건 통과 → 차트30%+수급대체70%+시황 (국내 watch recm 과 동일 공식)
  us watch analyze [그룹명] [news] 전 종목 채점

그룹명을 붙이면 로컬 대신 영웅문 Global 미국 관심그룹을 실시간 조회
(예: us watch recm Tech · us watch recm Tech news · us watch analyze Nasdaq).

Phase 3 예정: us buy / us sell (ust20000/ust20001) — 현재는 안내만.
"""

from __future__ import annotations

import threading

from overseas.groups import import_group, list_groups, load_group
from overseas.quotes import quote_items, resolve_ticker
from overseas.screener import US_BADGE, screen_blocks, screen_us_watchlist
from overseas.watchlist import MAX_ITEMS, STEX_LABELS, UsItem, manager as watchlist
from telegram.commands.news_flag import pop_news_flag
from telegram.commands.recm_cmd import start_locked
from telegram.tel_send import send_html_blocks, send_message
from utils import session
from utils.settings import get_us_watch_settings

_LOCAL_SOURCE = "로컬 미국 관심종목"
_SYNC_LIST_MAX = 8
_SKIPPED_SHOW = 8

USAGE = (
    "미국 주식 명령 (국내 watch 와 분리 · Phase 1~2 조회·추천)\n"
    "  us watch add {티커} [ND|NY|NA] — 예: us watch add NVDA · us watch add IBM NY\n"
    "  us watch del {티커}[, …]\n"
    "  us watch list [그룹명] — 로컬 또는 영웅문 그룹 종목·현재가\n"
    "  us watch clear\n"
    "  us watch groups — 영웅문 Global 미국 관심그룹\n"
    "  us watch group {그룹} — 그룹 종목·현재가\n"
    "  us watch import {그룹} — 로컬로 가져오기\n"
    "  us watch quote [티커|그룹] — 현재가\n"
    "  us watch recm [그룹명] [news] — 조건 통과 · 차트30%+수급대체70%+시황 (국내 watch recm 동일 공식)\n"
    "  us watch analyze [그룹명] [news] — 전 종목 채점\n"
    "거래소: ND=NASDAQ · NY=NYSE · NA=AMEX\n"
    "[그룹명] 을 붙이면 로컬 대신 영웅문 미국 관심그룹을 실시간 조회 (예: us watch recm Tech)\n"
    "※ 수급은 미국 투자자 TR 부재로 OBV·상대강도·거래량 대체 · us buy/sell 은 Phase 3"
)


def _host() -> str | None:
    host = session.get_host_url()
    return host if host and session.get_token() else None


def handle_us(command: str) -> str:
    text = command.strip().lstrip("/")
    parts = text.split()
    if len(parts) < 2 or parts[0].lower() != "us":
        return USAGE
    sub = parts[1].lower()
    if sub in ("buy", "sell"):
        return (
            "미국 주문(us buy/sell)은 아직 없습니다 (Phase 3).\n"
            "지금은 us watch recm / analyze 로 추천·스크리닝만 가능합니다. "
            "주문 TR: ust20000(매수)·ust20001(매도)."
        )
    if sub != "watch":
        return USAGE
    rest = parts[2:]
    if not rest:
        return USAGE
    action = rest[0].lower()
    arg = " ".join(rest[1:]).strip()
    if action == "add" and rest[1:]:
        return _handle_add(rest[1:])
    if action == "del" and arg:
        return _handle_del(arg)
    if action == "list":
        return _handle_list(arg)
    if action == "clear" and not arg:
        n = watchlist.clear()
        return f"미국 관심종목 {n}개를 모두 삭제했습니다."
    if action in ("groups", "hts"):
        return _handle_list(arg) if arg else _handle_groups()
    if action == "group" and arg:
        return _handle_list(arg)
    if action == "import" and arg:
        return _handle_import(arg)
    if action == "quote":
        return _handle_quote(arg)
    if action in ("recm", "analyze", "anal"):
        args, news = pop_news_flag(rest[1:])
        return _handle_screen(" ".join(args), include_all=action != "recm", news=news)
    if action == "help":
        return USAGE
    return USAGE


# ---------------------------------------------------------------------------
# 대상 종목 — 로컬 또는 영웅문 미국 관심그룹
# ---------------------------------------------------------------------------


def _skipped_note(skipped: list[str]) -> str:
    if not skipped:
        return ""
    shown = ", ".join(skipped[:_SKIPPED_SHOW]) + (" …" if len(skipped) > _SKIPPED_SHOW else "")
    return f"제외 {len(skipped)}개: {shown}"


def _resolve_items(host: str, group_query: str) -> tuple[list[UsItem], str, str] | str:
    """(대상 종목, 출처 표기, 안내 문구). group_query 없으면 로컬. 오류면 안내 문구."""
    if not group_query:
        items = watchlist.items()
        if not items:
            return (
                "등록된 미국 관심종목이 없습니다. us watch add {티커} 로 추가하거나 "
                "us watch import {그룹명} 으로 불러오세요."
            )
        return items, _LOCAL_SOURCE, ""
    load = load_group(host, group_query)
    if isinstance(load, str):
        return f"{load}"
    note = _skipped_note(load.skipped)
    if not load.items:
        return f"{load.source} 에 조회 가능한 종목이 없습니다." + (f"\n{note}" if note else "")
    return load.items, load.source, note


def _with_note(text: str, note: str) -> str:
    return f"{text}\n{note}" if note else text


# ---------------------------------------------------------------------------
# 관리
# ---------------------------------------------------------------------------


def _handle_add(tokens: list[str]) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."
    code = tokens[0].upper()
    stex = tokens[1].upper() if len(tokens) > 1 else ""
    if stex and stex not in STEX_LABELS:
        return f"거래소는 ND·NY·NA 중 하나여야 합니다. (입력: {stex})\n{USAGE}"
    resolved = resolve_ticker(host, code, stex)
    if isinstance(resolved, str):
        return f"{resolved}"
    try:
        item, is_new = watchlist.add(resolved.code, resolved.name, resolved.stex_tp)
    except ValueError as exc:
        return f"{exc}"
    exch = STEX_LABELS.get(item.stex_tp, item.stex_tp)
    if not is_new:
        return f"이미 등록됨: {item.label}"
    return (
        f"미국 관심종목 추가: {item.label}\n"
        f"현재가 ${resolved.price:,.2f}"
        + (f" ({resolved.change_pct:+.2f}%)" if resolved.change_pct is not None else "")
        + f" · {exch}"
    )


def _handle_del(raw: str) -> str:
    codes = [c.strip().upper() for c in raw.replace(",", " ").split() if c.strip()]
    removed, missing = [], []
    for code in codes:
        item = watchlist.remove(code)
        if item:
            removed.append(item.label)
        else:
            missing.append(code)
    lines = []
    if removed:
        lines.append(f"* 삭제: {', '.join(removed)}")
    if missing:
        lines.append(f"없음: {', '.join(missing)}")
    return "\n".join(lines) or "삭제할 티커를 입력하세요."


def _handle_groups() -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."

    def _job() -> None:
        try:
            groups = list_groups(host)
        except Exception as exc:
            send_message(f"미국 관심그룹 조회 실패: {exc}")
            return
        if not groups:
            send_message("미국 관심그룹이 없습니다. 영웅문 Global 에서 만들고 서버 저장하세요.")
            return
        lines = [f"영웅문 미국 관심그룹 {len(groups)}개"]
        first = ""
        for g in groups:
            first = first or g.name
            lines.append(f"· {g.name}({g.code})")
        if first:
            lines.append(
                f"종목·현재가: us watch list {first} · 추천: us watch recm {first} · "
                f"가져오기: us watch import {first}"
            )
        send_message("\n".join(lines))

    threading.Thread(target=_job, name="us-groups", daemon=True).start()
    return "미국 관심그룹 목록 조회 중…"


def _format_list(host: str, items: list[UsItem], source: str, note: str = "", group: str = "") -> str:
    """종목 리스트 + 현재가. 그룹이면 시세로 종목명도 채움."""
    quotes = quote_items(host, items)
    local = source == _LOCAL_SOURCE
    lines = [
        f"미국 관심종목 {len(items)}/{MAX_ITEMS}종목" if local else f"{source} {len(items)}종목"
    ]
    for idx, (item, q) in enumerate(zip(items, quotes), 1):
        name = q.name if q.ok and q.name else item.name or item.code
        label = f"{name}({item.code}/{STEX_LABELS.get(item.stex_tp, item.stex_tp)})"
        if q.ok:
            chg = f" ({q.change_pct:+.2f}%)" if q.change_pct is not None else ""
            price = f"${q.price:,.2f}{chg}"
        else:
            price = f"조회 실패({q.error})"
        added = f" · {item.added_at[5:10].replace('-', '/')} 등록" if local and item.added_at else ""
        lines.append(f"{idx}. {label} {price}{added}")
    if note:
        lines.append(note)
    suffix = f" {group}" if group else ""
    lines.append(
        f"명령: us watch recm{suffix} · us watch analyze{suffix} · us watch quote{suffix}"
    )
    return "\n".join(lines)


def _handle_list(group_query: str = "") -> str:
    host = _host()
    if group_query and not host:
        return "로그인이 필요합니다. (영웅문 미국 관심그룹 조회)"
    if not host:
        items = watchlist.items()
        if not items:
            return "등록된 미국 관심종목이 없습니다. us watch add {티커} 로 추가하세요."
        lines = [f"미국 관심종목 {len(items)}종목 (로그인 전이라 현재가 생략)"]
        lines += [
            f"{idx}. {i.label} · {i.added_at[5:10].replace('-', '/') if i.added_at else ''}"
            for idx, i in enumerate(items, 1)
        ]
        return "\n".join(lines)
    resolved = _resolve_items(host, group_query)
    if isinstance(resolved, str):
        return resolved
    items, source, note = resolved
    if len(items) <= _SYNC_LIST_MAX:
        return _format_list(host, items, source, note, group_query)

    def _job() -> None:
        try:
            send_message(_format_list(host, items, source, note, group_query))
        except Exception as exc:
            send_message(f"[us watch list] 현재가 조회 실패: {exc}")

    threading.Thread(target=_job, name="us-list", daemon=True).start()
    return f"{source} {len(items)}종목 현재가 조회 중…"


def _handle_import(query: str) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."

    def _job() -> None:
        result = import_group(host, query)
        if isinstance(result, str):
            send_message(f"{result}")
            return
        added, load = result
        lines = [
            f"{load.source} → 로컬 추가 {len(added)}종목 (전체 {len(watchlist.items())}/{MAX_ITEMS})"
        ]
        if added:
            lines.append(", ".join(i.label for i in added[:20]))
        note = _skipped_note(load.skipped)
        if note:
            lines.append(note)
        lines.append(f"추천: us watch recm · 분석: us watch analyze")
        send_message("\n".join(lines))

    busy = start_locked("uswatch", _job)
    return busy or f"'{query}' 그룹을 로컬 관심종목으로 가져오는 중…"


def _resolve_quote_targets(host: str, arg: str):
    """로컬 / 그룹 / 단일 티커. 그룹명이 티커와 겹치면 그룹 우선."""
    if not arg:
        items = watchlist.items()
        return items, _LOCAL_SOURCE if items else None
    load = load_group(host, arg)
    if not isinstance(load, str) and load.items:
        return load.items, load.source
    # 그룹 조회 실패 문구인데 티커일 수도 있음 → 티커 시도
    resolved = resolve_ticker(host, arg.split()[0])
    if isinstance(resolved, str):
        # 그룹을 못 찾았을 때의 안내를 우선 보여 줌
        if isinstance(load, str) and "찾지 못" in load:
            return f"{load}\n(티커로도 조회 실패: {resolved})", None
        return resolved, None
    return [UsItem(resolved.code, resolved.name, resolved.stex_tp, "")], f"티커 {resolved.code}"


def _handle_quote(arg: str) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."

    def _job() -> None:
        targets, source = _resolve_quote_targets(host, arg)
        if isinstance(targets, str):
            send_message(f"{targets}")
            return
        if not targets:
            send_message("종목이 없습니다. us watch add {티커} 또는 us watch import {그룹}")
            return
        quotes = quote_items(host, targets)
        lines = [f"{US_BADGE}", f"현재가 — {source} {len(quotes)}종목"]
        for q in quotes:
            if q.ok:
                chg = f" {q.change_pct:+.2f}%" if q.change_pct is not None else ""
                sec = f" · {q.sector}" if q.sector else ""
                lines.append(f"· {q.name}({q.code}/{q.stex_tp}) ${q.price:,.2f}{chg}{sec}")
            else:
                lines.append(f"· {q.code}: {q.error}")
        send_message("\n".join(lines))

    busy = start_locked("uswatch", _job)
    return busy or f"미국 현재가 조회 중… ({arg or '로컬 관심종목'})"


def _handle_screen(group_query: str = "", *, include_all: bool, news: bool = False) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."
    resolved = _resolve_items(host, group_query)
    if isinstance(resolved, str):
        return resolved
    items, source, note = resolved
    top_n = get_us_watch_settings()["top_n"]

    def _job() -> None:
        screen = screen_us_watchlist(
            host,
            items,
            include_all=include_all,
            news=news,
            progress=send_message,
            source=source,
        )
        send_html_blocks(screen_blocks(screen, top_n))

    busy = start_locked("uswatch", _job)
    if busy:
        return busy
    what = "전 종목 채점" if include_all else "조건검색 통과 종목 추천"
    return _with_note(
        f"{US_BADGE}\n{source} {len(items)}종목 {what} 시작 — 일봉 4조건 → "
        f"수급55%+차트25%+섹터5%+시황5%+유동성5%+재료5% (QQQ/SPY)"
        + (" + AI 뉴스" if news else "")
        + " (국내 watch recm 과 동일 총점 공식)",
        note,
    )
