"""jggs test / start jggs — 조건검색 실시간 (mkhr 장 시간 내 동작)."""

from __future__ import annotations

import threading
import time

from realtime.condition_search_client import run_condition_search_in_thread
from utils import session
from utils.jggs_assignments import list_items
from utils.market_hours import is_trading_session as is_market_open
from utils.settings import get_jggs_stex_tp, get_market_hours
from utils.stock_lookup import format_stock_label
from utils.stock_placeholder import STOCK_CODE_PLACEHOLDER, apply_stock_code

# stop jggs / stop jggs test — 완전 종료
stop_event = threading.Event()
_armed = False
_mode: str | None = None  # "test" | "auto"
_supervisor_thread: threading.Thread | None = None
_cond_seqs_cache: list[str] = []

_live_lists: dict[str, list[str]] = {}
_stock_status: dict[str, dict[str, str]] = {}
_cond_labels: dict[str, str] = {}
_triggered_entries: set[tuple[str, str]] = set()
# 조건검색 이탈 = 수급·모멘텀 약화 신호 (데드크로스 선제 청산과 AND)
_supply_weak: dict[str, float] = {}  # code → monotonic ts
_SUPPLY_WEAK_TTL_SEC = 1800  # 30분
_supply_lock = threading.Lock()

_WAIT_SEC = 30


def mark_supply_weak(stk_cd: str, *, now: float | None = None) -> None:
    import time as _time

    code = str(stk_cd or "").strip()
    if not code:
        return
    with _supply_lock:
        _supply_weak[code] = _time.monotonic() if now is None else now


def is_supply_weak(stk_cd: str, *, now: float | None = None, ttl_sec: float | None = None) -> bool:
    import time as _time

    code = str(stk_cd or "").strip()
    if not code:
        return False
    now = _time.monotonic() if now is None else now
    ttl = _SUPPLY_WEAK_TTL_SEC if ttl_sec is None else ttl_sec
    with _supply_lock:
        ts = _supply_weak.get(code)
        if ts is None:
            return False
        if now - ts > ttl:
            _supply_weak.pop(code, None)
            return False
        return True


def clear_supply_weak(stk_cd: str | None = None) -> None:
    with _supply_lock:
        if stk_cd is None:
            _supply_weak.clear()
        else:
            _supply_weak.pop(str(stk_cd), None)


def _unique_cond_seqs() -> list[str]:
    seen: set[str] = set()
    seqs: list[str] = []
    for item in list_items():
        seq = str(item.get("cond_seq", "")).strip()
        if not seq or seq in seen:
            continue
        seen.add(seq)
        seqs.append(seq)
    return seqs


def _load_cond_labels() -> None:
    global _cond_labels
    _cond_labels = {}
    for item in list_items():
        seq = str(item.get("cond_seq", "")).strip()
        if not seq:
            continue
        name = (item.get("cond_name") or "").strip()
        _cond_labels[seq] = name


def _title(cond_seq: str) -> str:
    from utils.condition_names import condition_label

    return condition_label(cond_seq, _cond_labels.get(cond_seq, ""))


def _event_kind(event: str) -> str:
    return (event.split()[0] if event else "").strip()


def _print_stock_list(cond_seq: str, reason: str) -> list[str]:
    codes = _live_lists.get(cond_seq, [])
    status_map = _stock_status.get(cond_seq, {})
    lines = [f"[jggs] ===== {_title(cond_seq)} 실시간 검색 목록 [{reason}] ====="]
    if not codes:
        lines.append("  (편입 종목 없음)")
    else:
        for stk_cd in codes:
            tag = status_map.get(stk_cd, "")
            line = f"  {format_stock_label(stk_cd)}"
            if tag:
                line += f"  · {tag}"
            lines.append(line)
    lines.append(f"[jggs] ----- 총 {len(codes)}종목 -----")
    for line in lines:
        print(line, flush=True)
    return lines


def _log_event(cond_seq: str, stk_cd: str, event: str) -> str:
    line = f"[jggs] >> {event} | {format_stock_label(stk_cd)} | {_title(cond_seq)}"
    print(line, flush=True)
    return line


def _notify_telegram(lines: list[str]) -> None:
    from telegram.tel_send import send_message

    try:
        send_message("\n".join(lines))
    except Exception as exc:
        print(f"[jggs] 텔레그램 전송 실패: {exc}", flush=True)


def _commands_for_cond(cond_seq: str) -> list[str]:
    seq = str(cond_seq).strip()
    commands: list[str] = []
    for item in list_items():
        if str(item.get("cond_seq", "")).strip() != seq:
            continue
        cmd = (item.get("command") or "").strip()
        if cmd and STOCK_CODE_PLACEHOLDER.search(cmd):
            commands.append(cmd)
    return commands


def _execute_assignments(cond_seq: str, stk_cd: str) -> None:
    from telegram.commands.dispatch import dispatch_command

    templates = _commands_for_cond(cond_seq)
    if not templates:
        print(f"[jggs] 조건식 {cond_seq}에 실행할 명령이 없습니다.", flush=True)
        return

    from utils.holdings import auto_trade_buy_block_reason, fetch_held_codes

    host = session.get_host_url()
    held_codes = fetch_held_codes(host) if host else set()

    for template in templates:
        cmd = apply_stock_code(template, stk_cd)
        if cmd.strip().lower().startswith("buy "):
            block = auto_trade_buy_block_reason(stk_cd, held_codes)
            if block:
                print(f"[jggs] {block}", flush=True)
                continue
        print(f"[jggs] 명령 실행: {cmd}", flush=True)
        from utils.trade_strategy import strategy_scope

        with strategy_scope("jggs"):
            reply = dispatch_command(cmd)
        label = format_stock_label(stk_cd)
        if reply is None:
            print(f"[jggs] {label}: 처리되지 않은 명령", flush=True)
        else:
            preview = reply.splitlines()[0]
            print(f"[jggs] {label}: {preview}", flush=True)


def _on_snapshot(cond_seq: str, codes: list[str]) -> None:
    unique = list(dict.fromkeys(codes))
    _live_lists[cond_seq] = unique
    _stock_status[cond_seq] = {cd: "초기" for cd in unique}
    if _mode != "test":
        return
    header = f"[jggs] >> 초기 조회 | {_title(cond_seq)} | {len(unique)}종목"
    print(header, flush=True)
    lines = [header]
    for stk_cd in unique:
        lines.append(_log_event(cond_seq, stk_cd, "초기"))
    lines.extend(_print_stock_list(cond_seq, "최초 조회"))
    _notify_telegram(lines)


def _on_stock_event(cond_seq: str, stk_cd: str, event: str) -> None:
    if event == "조회":
        return

    kind = _event_kind(event)
    lst = _live_lists.setdefault(cond_seq, [])
    status_map = _stock_status.setdefault(cond_seq, {})

    if kind == "이탈":
        _triggered_entries.discard((cond_seq, stk_cd))
        if stk_cd in lst:
            lst.remove(stk_cd)
        status_map.pop(stk_cd, None)
        mark_supply_weak(stk_cd)
        print(f"[jggs] 수급 약화 표시: {format_stock_label(stk_cd)} (조건 이탈)", flush=True)
        if _mode == "test":
            lines = [_log_event(cond_seq, stk_cd, event)]
            lines.extend(_print_stock_list(cond_seq, "이탈 반영"))
            _notify_telegram(lines)
        return

    if stk_cd not in lst:
        lst.append(stk_cd)
    status_map[stk_cd] = event

    if _mode == "test":
        lines = [_log_event(cond_seq, stk_cd, event)]
        lines.extend(_print_stock_list(cond_seq, "편입 반영"))
        _notify_telegram(lines)
        return

    if _mode == "auto" and kind == "편입":
        _log_event(cond_seq, stk_cd, event)
        key = (cond_seq, stk_cd)
        if key in _triggered_entries:
            print(
                f"[jggs] 이미 실행한 편입 종목 skip: {format_stock_label(stk_cd)}",
                flush=True,
            )
            return
        _triggered_entries.add(key)
        _execute_assignments(cond_seq, stk_cd)


def _should_continue_session() -> bool:
    return _armed and not stop_event.is_set() and is_market_open()


def _run_one_session(cond_seqs: list[str]) -> None:
    token = session.get_token()
    socket_base = session.get_socket_url()
    if not token or not socket_base:
        print("[jggs] 로그인/소켓 URL 없음", flush=True)
        return

    run_condition_search_in_thread(
        socket_base,
        token,
        cond_seqs,
        stop_event,
        on_snapshot=_on_snapshot,
        on_code=_on_stock_event,
        should_continue=_should_continue_session,
    )


def _wait_while_paused() -> None:
    start_str, end_str = get_market_hours()
    print(
        f"[jggs] 장 외 시간 — 일시 정지 (mkhr {start_str}~{end_str})",
        flush=True,
    )
    while _armed and not stop_event.is_set() and not is_market_open():
        if stop_event.wait(timeout=_WAIT_SEC):
            break
    if _armed and not stop_event.is_set() and is_market_open():
        print("[jggs] 장 시작 — jggs 재개", flush=True)


def _supervisor_loop(cond_seqs: list[str]) -> None:
    global _live_lists, _stock_status, _triggered_entries

    _live_lists = {seq: [] for seq in cond_seqs}
    _stock_status = {seq: {} for seq in cond_seqs}
    _triggered_entries = set()
    clear_supply_weak()

    try:
        while _armed and not stop_event.is_set():
            if not is_market_open():
                _wait_while_paused()
                if not _armed or stop_event.is_set():
                    break
                continue

            _run_one_session(cond_seqs)

            if stop_event.is_set() or not _armed:
                break
            if not is_market_open():
                continue
            time.sleep(1)
    finally:
        pass


def _format_subscribed_labels(cond_seqs: list[str], items: list[dict]) -> str:
    labels: list[str] = []
    seen: set[str] = set()
    for item in items:
        seq = str(item.get("cond_seq", ""))
        if seq not in cond_seqs or seq in seen:
            continue
        seen.add(seq)
        from utils.condition_names import condition_label

        labels.append(condition_label(seq, (item.get("cond_name") or "").strip()))
    return ", ".join(labels)


def _start(mode: str) -> str:
    global _supervisor_thread, _armed, _mode, _cond_seqs_cache

    if _armed:
        stop_hint = "stop jggs test" if _mode == "test" else "stop jggs"
        return f"jggs가 이미 실행 중입니다 ({_mode}). 중지: {stop_hint}"

    if not session.get_token() or not session.get_host_url():
        return "로그인이 필요합니다."

    items = list_items()
    if not items:
        return "jggs 목록이 비어 있습니다. jggs add 로 조건식을 등록하세요."

    cond_seqs = _unique_cond_seqs()
    if not cond_seqs:
        return "유효한 조건식 번호가 없습니다."

    if mode == "auto":
        missing = [s for s in cond_seqs if not _commands_for_cond(s)]
        if missing:
            from utils.condition_names import condition_label

            return (
                f"{', '.join(condition_label(s, _cond_labels.get(s, '')) for s in missing)}에 ( )/() 포함 명령이 없습니다. "
                "jggs add 로 등록하세요."
            )

    _load_cond_labels()
    stop_event.clear()
    _cond_seqs_cache = cond_seqs
    _mode = mode
    _armed = True
    _supervisor_thread = threading.Thread(
        target=_supervisor_loop,
        args=(cond_seqs,),
        name=f"jggs-{mode}-supervisor",
        daemon=True,
    )
    _supervisor_thread.start()

    stex = get_jggs_stex_tp()
    labels = _format_subscribed_labels(cond_seqs, items)
    start_str, end_str = get_market_hours()
    market_note = (
        "장 시간 내 WebSocket 구독 중"
        if is_market_open()
        else f"장 외 — {start_str}부터 자동 재개"
    )
    print(
        f"[jggs] {mode} armed - 조건식 {len(cond_seqs)}개, stex_tp={stex}, {market_note}",
        flush=True,
    )

    common = (
        f"구독: {labels}\n"
        f"거래소 stex_tp: {stex}\n"
        f"장 시간(mkhr): {start_str}~{end_str} (장外 일시 정지, 장 시작 재개)\n"
        "완전 종료: "
    )

    if mode == "test":
        return (
            "jggs test 를 시작했습니다.\n"
            + common
            + "stop jggs test\n"
            + "터미널·텔레그램: 초기/편입/이탈 + 종목 목록 (장 중만)"
        )

    return (
        "jggs 자동 실행을 시작했습니다.\n"
        + common
        + "stop jggs\n"
        + "장 중 편입 시 등록 명령 실행 (( ) → 종목코드)"
    )


def _stop(expected_mode: str | None) -> str:
    global _supervisor_thread, _armed, _live_lists, _stock_status, _mode

    if not _armed:
        if expected_mode == "test":
            return "실행 중인 jggs test 가 없습니다."
        if expected_mode == "auto":
            return "실행 중인 jggs 자동 실행이 없습니다."
        return "실행 중인 jggs 가 없습니다."

    if expected_mode and _mode != expected_mode:
        if expected_mode == "test":
            return "jggs test 가 아닌 모드입니다. stop jggs 를 사용하세요."
        return "jggs test 모드입니다. stop jggs test 를 사용하세요."

    _armed = False
    stop_event.set()

    if _supervisor_thread and _supervisor_thread.is_alive():
        _supervisor_thread.join(timeout=12)

    _supervisor_thread = None
    stopped = _mode
    _mode = None
    _live_lists = {}
    _stock_status = {}
    print(f"[jggs] {stopped} 완전 종료", flush=True)

    if stopped == "test":
        return "jggs test 를 중지했습니다."
    return "jggs 자동 실행을 중지했습니다."


def start_jggs_test() -> str:
    return _start("test")


def start_jggs_auto() -> str:
    return _start("auto")


def stop_jggs_test() -> str:
    return _stop("test")


def stop_jggs_auto() -> str:
    return _stop("auto")


def is_running() -> bool:
    return _armed
