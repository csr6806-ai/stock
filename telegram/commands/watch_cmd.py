"""watch 명령 — 관심종목(Watchlist) 관리 + 관심종목 전용 추천·자동 매수·매도.

  watch add {종목명|코드}[, …]     관심종목 추가 (ka10001 로 실제 종목인지 확인, 콤마로 여러 개)
  watch del {종목명|코드}[, …]     관심종목 삭제
  watch list                       등록 종목·등록일·현재가
  watch clear                      전체 초기화
  watch recm [news]                조건검색(골든크로스·눌림목·거래량 급증·RSI 과매도 탈출) 통과 종목 recmtotal 채점 추천
  watch analyze [news]             조건 미통과 종목까지 전 종목 채점 (조건 통과 여부 함께 표시)
  watch buy {투자금액} [news]      관심종목 풀 순차 배정 3분할 매수 + 자동 손절 (auto buy 와 같은 안전장치)
  watch sell [news]                보유 중인 관심종목만 듀얼 트랙 매도 진단 → y/n 승인 후 시장가 매도
  watch groups                     영웅문(HTS·MTS) 관심그룹 목록 + 그룹별 종목 실시간 조회 (ka01300·ka01301)
  watch group {그룹명}             그 그룹 종목 리스트·현재가 (= watch list {그룹명})
  watch import {그룹명}            영웅문 관심그룹 종목을 로컬 관심종목에 합침 (ka01301)
  watch real [계좌] …              타사 계좌(한투 등) 수동 잔고 등록·실시간 수익률 (telegram/commands/watch_real_cmd.py)
list·recm·analyze·buy·sell 뒤에 영웅문 그룹명을 붙이면 로컬 관심종목 대신 그 그룹을 실시간 조회해 쓴다.
  (예: watch recm 지수 news · watch buy 1000000 지수 · watch sell 지수)
앞의 '/' 는 있어도 없어도 된다. 기존 auto·recm 명령과 상태(분할 매매·손절 감시·매도 승인 대기)는 공유한다.
"""

from __future__ import annotations

import threading

from telegram.commands.auto_cmd import MIN_BUDGET, parse_amount
from telegram.commands.news_flag import pop_news_flag
from telegram.commands.panic_cmd import offer_pending
from telegram.commands.recm_cmd import start_locked
from telegram.commands.sell_cmd import _on_expire, format_diagnosis
from telegram.tel_send import send_html_blocks, send_message
from trading import auto_sell
from trading.auto_buy import AutoBuyError, fit_budget_to_deposit, is_max_deposit_mode, market_closed_reason
from trading.total_score import weights_text
from trading.auto_sell import AutoSellError
from trading.fractional_manager import MAX_STEP
from trading.portfolio_manager import try_portfolio
from trading.watch_screener import QUERY_INTERVAL_SEC, WATCH_BADGE, badge_html, screen_blocks, screen_watchlist
from trading.watch_trader import format_watch_buy_report, run_watch_buy
from trading.watchlist_manager import (
    MAX_ITEMS,
    GroupLoad,
    WatchItem,
    import_kiwoom_group,
    load_all_kiwoom_groups,
    load_kiwoom_group,
    manager as watchlist,
    quote_items,
    verify_stock,
)
from utils.helpers import login_host as _host
from utils.settings import get_watch_settings
from utils.stock_lookup import resolve_stk_cd_query

USAGE = (
    "관심종목(Watchlist) 명령\n"
    "  watch add {종목명|코드}[, …] — 추가 (예: watch add 삼성전자, 알테오젠)\n"
    "  watch del {종목명|코드}[, …] — 삭제\n"
    "  watch list [그룹명] — 등록 종목·등록일·현재가\n"
    "  watch clear — 전체 초기화\n"
    "  watch recm [그룹명] [news] — 조건검색 통과 종목 recmtotal 추천\n"
    "  watch analyze [그룹명] [news] — 전 종목 채점 (조건 통과 여부 표시)\n"
    "  watch buy {투자금액} [그룹명] [news] — 순차 매수 + 자동 손절 (3분할 · 같은 종목은 하루 1회 · 총점 70점 초과는 오전·오후 각 1회 · 예: watch buy 1000000 news)\n"
    "  watch sell [그룹명] [news] — 보유 중인 관심종목 매도 진단 → y/n 승인 후 시장가 매도\n"
    "  watch groups — 영웅문 관심그룹 목록 + 그룹별 종목 (실시간 조회)\n"
    "  watch group {그룹명} — 그 그룹 종목 리스트·현재가 (예: watch group 관심종목)\n"
    "  watch import {그룹명} — 영웅문 관심그룹 종목을 관심종목에 추가 (예: watch import 지수)\n"
    "  watch hygiene [그룹명] — 관심종목 정예화 (룰+AI, 장애 시 rule-fallback · PRUNE → y 삭제)\n"
    "  watch timing — 실시간 디바운싱·MTF·선제 청산 현황\n"
    "[그룹명] 을 붙이면 로컬 관심종목 대신 영웅문 관심그룹을 실시간 조회 (예: watch recm 지수)\n"
    "  watch real [계좌] — 타사 계좌(한투 등) 수동 잔고 실시간 수익률 (watch real 로 사용법)"
)
_SYNC_LIST_MAX = 8  # 이보다 많으면 현재가 조회를 백그라운드로
_SKIPPED_SHOW = 5
_GROUP_NAMES_SHOW = 10
_LOCAL_SOURCE = "관심종목"


def _split_queries(rest: str) -> list[str]:
    if "," in rest:
        return [q.strip() for q in rest.split(",") if q.strip()]
    return [rest.strip()] if rest.strip() else []


def handle_watch(command: str) -> str:
    text = command.strip().lstrip("/")
    head, _, rest = text.partition(" ")
    sub, _, arg = rest.strip().partition(" ")
    sub = sub.lower()
    if sub == "real":
        from telegram.commands.watch_real_cmd import handle_watch_real

        return handle_watch_real(arg)
    args, news = pop_news_flag(arg.split())
    if sub == "add" and arg.strip():
        return _handle_add(arg)
    if sub in ("del", "delete", "remove", "rm") and arg.strip():
        return _handle_del(arg)
    if sub == "list":
        return _handle_list(" ".join(arg.split()))
    if sub == "clear" and not arg.strip():
        return _handle_clear()
    if sub in ("groups", "group", "hts"):
        return _handle_list(" ".join(arg.split())) if arg.strip() else _handle_groups()
    if sub == "import" and arg.strip():
        return _handle_import(" ".join(arg.split()))
    if sub in ("hygiene", "hy", "prune"):
        return _handle_hygiene(" ".join(args) if args else "")
    if sub in ("timing", "debounce", "mtf") and not arg.strip():
        return _handle_timing()
    if sub in ("recm", "analyze", "anal"):
        return _handle_screen(" ".join(args), include_all=sub != "recm", news=news)
    if sub == "buy" and args:
        return _handle_buy(args[0], " ".join(args[1:]), news)
    if sub == "sell":
        return _handle_sell(" ".join(args), news)
    return USAGE


def _handle_timing() -> str:
    from realtime.signal_debounce import get_debouncer
    from trading.mtf_filter import format_timing_report

    d = get_debouncer()
    return format_timing_report(debounce_blocked=d.stats.blocked + d.stats.snapshot_blocked)


# ---------------------------------------------------------------------------
# 대상 종목 — 로컬 관심종목 또는 영웅문 관심그룹
# ---------------------------------------------------------------------------


def _skipped_note(load: GroupLoad) -> str:
    if not load.skipped:
        return ""
    shown = ", ".join(load.skipped[:_SKIPPED_SHOW]) + (" …" if len(load.skipped) > _SKIPPED_SHOW else "")
    return f"주식 종목이 아닌 항목 {len(load.skipped)}개 제외 (지수·업종 등): {shown}"


def _resolve_items(host: str, group_query: str) -> tuple[list[WatchItem], str, str] | str:
    """(대상 종목, 출처 표기, 안내 문구). group_query 가 없으면 로컬 관심종목. 오류면 안내 문구."""
    if not group_query:
        items = watchlist.items()
        if not items:
            return (
                "등록된 관심종목이 없습니다. watch add {종목명|코드} 로 추가하거나 "
                "watch import {영웅문 그룹명} 으로 불러오세요."
            )
        return items, _LOCAL_SOURCE, ""
    load = load_kiwoom_group(host, group_query)
    if isinstance(load, str):
        return f"{load}"
    note = _skipped_note(load)
    if not load.items:
        return f"{load.source} 에 조회 가능한 주식 종목이 없습니다." + (f"\n{note}" if note else "")
    return load.items, load.source, note


def _with_note(text: str, note: str) -> str:
    return f"{text}\n{note}" if note else text


# ---------------------------------------------------------------------------
# 관리
# ---------------------------------------------------------------------------


def _handle_add(arg: str) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다. (종목 확인에 키움 시세 조회를 씁니다)"
    queries = _split_queries(arg)
    if len(queries) == 1 and " " in queries[0] and isinstance(verify_stock(host, queries[0]), str):
        queries = queries[0].split()
    lines = []
    for query in queries:
        found = verify_stock(host, query)
        if isinstance(found, str):
            lines.append(f"{found}")
            continue
        code, name, price = found
        try:
            item, added = watchlist.add(code, name)
        except ValueError as exc:
            lines.append(f"{name}({code}): {exc}")
            break
        lines.append(
            f"{item.label} 관심종목 추가 · 현재가 {price:,}원" if added else f"{item.label} 은(는) 이미 등록된 관심종목입니다."
        )
    lines.append(f"관심종목 {len(watchlist.items())}/{MAX_ITEMS}종목 (watch list 로 확인)")
    return "\n".join(lines)


def _find_code(query: str) -> str | None:
    q = query.strip()
    for item in watchlist.items():
        if q in (item.code, item.name) or q.lower() == item.name.lower():
            return item.code
    code, _ = resolve_stk_cd_query(q, host=_host())
    return code


def _handle_del(arg: str) -> str:
    lines = []
    for query in _split_queries(arg):
        code = _find_code(query)
        removed = watchlist.remove(code) if code else None
        lines.append(f"{removed.label} 관심종목 삭제" if removed else f"관심종목에 없는 종목입니다: {query}")
    lines.append(f"관심종목 {len(watchlist.items())}종목")
    return "\n".join(lines)


def _handle_clear() -> str:
    removed = watchlist.clear()
    if not removed:
        return "등록된 관심종목이 없습니다."
    return f"[OK] 관심종목 {removed}종목을 모두 삭제했습니다. (분할 매매·손절 감시 상태는 그대로)"


def _groups_text(host: str) -> str:
    loads = load_all_kiwoom_groups(host)
    if isinstance(loads, str):
        return f"{loads}"
    lines = [f"영웅문 관심그룹 {len(loads)}개 (키움 서버 실시간 조회)"]
    first = ""
    for idx, load in enumerate(loads, 1):
        if isinstance(load, str):
            lines.append(f"{idx}. [ERR] {load}")
            continue
        name = load.group.name or load.group.code
        first = first or name
        lines.append(f"{idx}. {name} (그룹코드 {load.group.code}) · {len(load.items)}종목")
        if load.items:
            shown = ", ".join(i.name for i in load.items[:_GROUP_NAMES_SHOW])
            more = f" 외 {len(load.items) - _GROUP_NAMES_SHOW}" if len(load.items) > _GROUP_NAMES_SHOW else ""
            lines.append(f"   {shown}{more}")
        if load.skipped:
            lines.append(f"   (주식 종목 아닌 항목 {len(load.skipped)}개 제외)")
    if first:
        lines.append(f"종목 리스트·현재가: watch group {first} · 추천: watch recm {first} · 가져오기: watch import {first}")
    return "\n".join(lines)


def _handle_groups() -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."

    def _job() -> None:
        try:
            send_message(_groups_text(host))
        except Exception as exc:
            send_message(f"영웅문 관심그룹 조회 실패: {exc}")

    threading.Thread(target=_job, name="watch-groups", daemon=True).start()
    return "영웅문 관심그룹·그룹별 종목 실시간 조회 중… (그룹당 약 0.5초)"


def _handle_import(group_query: str) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."
    result = import_kiwoom_group(host, group_query)
    if isinstance(result, str):
        return f"{result}"
    load, added, existing = result
    lines = [f"{load.source} {len(load.items)}종목 불러옴 → 신규 {len(added)} · 이미 등록 {existing}"]
    lines += [f"{item.label}" for item in added]
    note = _skipped_note(load)
    if note:
        lines.append(note)
    lines.append(f"관심종목 {len(watchlist.items())}/{MAX_ITEMS}종목 (watch list 로 확인)")
    return "\n".join(lines)


def _list_text(host: str, items: list[WatchItem], source: str, note: str = "", group: str = "") -> str:
    quotes = quote_items(host, items)
    portfolio = try_portfolio(host)
    local = not group
    lines = [f"관심종목 {len(items)}/{MAX_ITEMS}종목" if local else f"{source} {len(items)}종목"]
    for idx, q in enumerate(quotes, 1):
        if q.error:
            price = f"현재가 조회 실패({q.error})"
        else:
            chg = f" ({q.change_pct:+.2f}%)" if q.change_pct is not None else ""
            price = f"{q.price:,}원{chg}"
        held = " · 보유" if portfolio and portfolio.position(q.item.code) else ""
        added = f" · {q.item.added_at[5:10].replace('-', '/')} 등록" if local else ""
        lines.append(f"{idx}. {q.item.label} {price}{added}{held}")
    if note:
        lines.append(note)
    suffix = f" {group}" if group else ""
    lines.append(
        f"명령: watch recm{suffix} · watch buy {{금액}}{suffix} · watch sell{suffix} (뒤에 news 로 AI 뉴스 반영)"
    )
    return "\n".join(lines)


def _handle_list(group_query: str = "") -> str:
    host = _host()
    if group_query and not host:
        return "로그인이 필요합니다. (영웅문 관심그룹 조회)"
    if not host:
        items = watchlist.items()
        if not items:
            return "등록된 관심종목이 없습니다. watch add {종목명|코드} 로 추가하세요."
        lines = [f"관심종목 {len(items)}종목 (로그인 전이라 현재가 생략)"]
        lines += [f"{idx}. {i.label} · {i.added_at[5:10].replace('-', '/')} 등록" for idx, i in enumerate(items, 1)]
        return "\n".join(lines)
    resolved = _resolve_items(host, group_query)
    if isinstance(resolved, str):
        return resolved
    items, source, note = resolved
    if len(items) <= _SYNC_LIST_MAX:
        return _list_text(host, items, source, note, group_query)

    def _job() -> None:
        try:
            send_message(_list_text(host, items, source, note, group_query))
        except Exception as exc:
            send_message(f"[watch list] 현재가 조회 실패: {exc}")

    threading.Thread(target=_job, name="watch-list", daemon=True).start()
    return f"{source} {len(items)}종목 현재가 조회 중… (종목당 약 {QUERY_INTERVAL_SEC}초)"


# ---------------------------------------------------------------------------
# 추천·분석
# ---------------------------------------------------------------------------


def _handle_screen(group_query: str = "", *, include_all: bool, news: bool) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."
    resolved = _resolve_items(host, group_query)
    if isinstance(resolved, str):
        return resolved
    items, source, note = resolved
    top_n = get_watch_settings()["top_n"]

    def _job() -> None:
        screen = screen_watchlist(
            host, items, news=news, include_all=include_all, progress=send_message, source=source
        )
        send_html_blocks(screen_blocks(screen, top_n))

    busy = start_locked("watch", _job)
    if busy:
        return busy
    what = "전 종목 채점" if include_all else "조건검색 통과 종목 추천"
    return _with_note(
        f"{WATCH_BADGE}\n{source} {len(items)}종목 {what} 시작 — 일봉 조건검색(골든크로스·눌림목·거래량 급증·RSI 과매도 탈출) → "
        f"recmtotal({weights_text()}{' + AI 뉴스' if news else ''}) 채점 (종목당 약 6초)",
        note,
    )


# ---------------------------------------------------------------------------
# 자동 매수·매도
# ---------------------------------------------------------------------------


def _handle_buy(raw: str, group_query: str, news: bool) -> str:
    budget = parse_amount(raw)
    if budget is None:
        return f"투자금액은 숫자로 입력하세요. (입력: {raw})\n사용법: watch buy {{투자금액}} [그룹명] [news]"
    if budget < MIN_BUDGET:
        return f"투자금액은 {MIN_BUDGET:,}원 이상으로 입력하세요."
    host = _host()
    if not host:
        return "로그인이 필요합니다."
    closed = market_closed_reason()
    if closed:
        return f"Watch Buy 거부: {closed}"
    resolved = _resolve_items(host, group_query)
    if isinstance(resolved, str):
        return resolved
    items, source, note = resolved
    count = len(items)
    fit_note = ""
    try:
        requested = budget
        budget, deposit = fit_budget_to_deposit(host, budget, min_budget=MIN_BUDGET)
        if budget < requested:
            fit_note = f"\n[예산 조정] 요청 {requested:,}원 → D+2 예수금 {deposit:,}원"
    except AutoBuyError as exc:
        return f"Watch Buy 취소: {exc}"
    except Exception as exc:
        return f"Watch Buy 취소: 예수금 조회 중 오류 — {exc}"

    def _job() -> None:
        try:
            out = run_watch_buy(
                host, budget, progress=send_message, news=news, items=items,
                source="" if source == _LOCAL_SOURCE else source,
            )
        except AutoBuyError as exc:
            send_message(f"Watch Buy 취소: {exc}")
            return
        send_message(format_watch_buy_report(out))
        offer_pending(out.buy.panic_pending)

    busy = start_locked("watchbuy", _job)
    if busy:
        return busy
    min_score = get_watch_settings()["min_score"]
    split_note = (
        f"최대예수금 모드 — {MAX_STEP}분할 (타겟의 1/{MAX_STEP}씩, 같은 종목은 하루 1회, 총점 70점 초과는 오전·오후 각 1회)"
        if is_max_deposit_mode(budget, deposit)
        else f"{MAX_STEP}분할 순차 매수 (평가 500만원 이하면 최대 7회)"
    )
    return _with_note(
        f"{WATCH_BADGE}\n[Watch Buy] 시작 — {source} {count}종목 · 예산 {budget:,}원 (D+2 추정예수금 {deposit:,}원)"
        + fit_note
        + (" · news 옵션 적용 (+AI 뉴스 분석)" if news else "")
        + f"\n조건검색 통과 → recmtotal 채점 → {min_score}점 이상 1순위부터 {split_note} "
        "(시황 게이트·비중 20% 한도·추매 검증·접수 즉시 자동 손절 감시)",
        note,
    )


def _handle_sell(group_query: str, news: bool) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."
    resolved = _resolve_items(host, group_query)
    if isinstance(resolved, str):
        return resolved
    items, source, group_note = resolved
    codes = {item.code for item in items}

    def _job() -> None:
        try:
            result = auto_sell.run_diagnosis(
                host, None, progress=send_message, on_expire=_on_expire, news=news, codes=codes
            )
        except AutoSellError as exc:
            send_message(f"Watch Sell 취소: {exc}")
            return
        blocks = format_diagnosis(result)
        blocks[0] = f"{badge_html()}\n{blocks[0]}"
        send_html_blocks(blocks)
        from telegram.commands.sell_cmd import maybe_auto_execute_pending

        maybe_auto_execute_pending(host, result, label="Watch Sell")

    busy = start_locked("watchsell", _job)
    if busy:
        return busy
    from utils.settings import require_trade_confirm

    closed = market_closed_reason()
    note = f"\n장 시간 외라 진단만 합니다 ({closed})" if closed else ""
    approve = "y 승인 후" if require_trade_confirm() else "자동 집행(y 생략) 후"
    return _with_note(
        f"{WATCH_BADGE}\nWatch Sell 진단 시작 — {source} {len(codes)}종목 중 보유 종목만 듀얼 트랙(익절·위험) · "
        f"1/5/20/60일 수급 진단 → [FULL] 70점↑·절대 손절 3/3 전량 · [2/3] 누적 · [1/3] 누적 을 {approve} 시장가 매도"
        + (" · news: AI 뉴스 악재 위험 가산" if news else "")
        + note,
        group_note,
    )


def _handle_hygiene(group_query: str) -> str:
    from trading.watchlist_hygiene import format_hygiene, run_hygiene, set_prune_pending
    from trading.watchlist_manager import DEFAULT_GROUP

    group = group_query.strip() or DEFAULT_GROUP

    def _job() -> None:
        try:
            result = run_hygiene(group, progress=send_message)
            send_message(format_hygiene(result))
            if result.prunes and not result.removed and not result.skipped:
                set_prune_pending(group, result.prunes, 300)
        except Exception as exc:
            send_message(f"[watch hygiene] 실패: {exc}")

    busy = start_locked("watchhygiene", _job)
    if busy:
        return busy
    return f"watch hygiene 시작 — 그룹 '{group}' 룰+AI 정예화 점검 (주문 없음)"
