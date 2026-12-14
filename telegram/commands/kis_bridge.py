"""kis {키움과 동일한 명령} — 한국투자증권 API 라우터."""

from __future__ import annotations

import re

from kis.kis_auth import login, logout
from kis.kis_session import KisSessionError, is_logged_in
from telegram.commands import dispatch as kiwoom_dispatch
from telegram.commands.kis_cmd import USAGE, format_login_report, format_status
from utils.public_ip import append_public_ip_to_message
from utils.settings import get_kis


def _kis_login_fail(mode: str, exc: BaseException) -> str:
    """키움 login 실패와 동일하게 공인 IP 안내 + ops 기록."""
    try:
        from utils.ops_events import record_ops_event

        record_ops_event(f"kis-login-{mode}", str(exc), level="error")
    except Exception:
        pass
    return append_public_ip_to_message(f"한투 로그인 실패: {exc}")

_KIWOOM_ONLY = frozenset(
    {
        "us",
        "jggs",
        "gdcrs",
        "ddcrs",
        "panic",
        "pick",
        "anss",
        "recmsd",
        "recm",
        "rank",
        "ccl",
    }
)

_SHARED_OK = frozenset(
    {
        "help",
        "blacklist",
        "cooldown",
        "mxhold",
        "time",
        "tpr",
        "slr",
        "trst",
        "weight",
        "weights",
        "setweight",
        "params",
        "param",
        "setparam",
        "sched",
        "schedule",
        "스케줄",
        "rsv",
        "log",
        "ip",
        "변경이력",
        "changelog",
        "복기",
        "review",
        "gitpush",
        "mkhr",
        "gdcrs",
        "params",
        "autoreload",
        "devreload",
        "power",
        "restart",
    }
)


def kis_usage() -> str:
    return (
        USAGE
        + "\n\n[kis 미러 — 키움과 같은 접두사 제외하고 동일하게]\n"
        "  kis login paper | kis r | kis srch 삼성전자 | kis buy 005930 1\n"
        "  kis anal | kis sell (y/n) | kis watch · kis auto buy\n"
        "  kis recmchart/recmtotal {seq} | kis cond (실전+hts_id)\n"
        "  설정 공통: kis help | kis blacklist list | kis sched …\n"
        "  키움 전용(미러 불가): us jggs rank … · kis watch/auto/recmchart 지원"
    )


def _require_kis() -> str | None:
    """세션 없으면 캐시에서 자동 복원 시도 (키움은 login 필수)."""
    if is_logged_in():
        return None
    try:
        from kis.kis_auth import ensure_session

        ensure_session()
    except Exception as exc:
        return f"한투 세션이 없습니다. kis login paper | kis login real ({exc})"
    if not is_logged_in():
        return "한투 세션이 없습니다. kis login paper | kis login real"
    return None


def _order_gate() -> str | None:
    from kis.kis_session import get_mode

    err = _require_kis()
    if err:
        return err
    if get_mode() == "real" and not get_kis().get("enabled"):
        return (
            "실전 주문 차단: settings.json kis.enabled=true 후 재시도.\n"
            "(모의는 kis login paper 후 buy/sell)"
        )
    return None


def _unsupported(head: str, cmd: str) -> str:
    alt = {
        "recmsd": "kis recmtotal {seq}",
        "recm": "kis recmtotal {seq}",
        "rank": "kis srch · (순위 TR 미구현)",
        "us": "kis — 미국주식은 us 명령(키움) 유지",
        "jggs": "kis cond (실전 조건 목록)",
    }.get(head, "")
    hint = f"\n대안: {alt}" if alt else ""
    return (
        f"[KIS 미지원] '{cmd.split()[0]}' 은 키움 API(웹소켓·영웅문) 전용입니다.{hint}\n"
        "지원 목록: kis help"
    )


def dispatch_kis_mirror(command: str) -> str | None:
    cmd = command.strip().lstrip("/")
    lower = cmd.lower()
    if not cmd:
        return kis_usage()
    head = lower.split()[0] if lower else ""

    if lower == "login paper":
        try:
            return format_login_report(login("paper"))
        except (KisSessionError, OSError) as exc:
            return _kis_login_fail("paper", exc)
    if lower == "login real":
        try:
            return format_login_report(login("real"))
        except (KisSessionError, OSError) as exc:
            return _kis_login_fail("real", exc)
    if lower in ("logout", "로그아웃"):
        logout()
        return "한투 세션을 종료했습니다."
    if lower in ("status", "stts", "상태"):
        return format_status()

    if lower in ("r", "report"):
        gate = _require_kis()
        if gate:
            return gate
        from kis.kis_report import build_account_report

        try:
            return build_account_report()
        except KisSessionError as exc:
            return f"한투 조회 실패: {exc}"

    if lower.startswith("srch "):
        gate = _require_kis()
        if gate:
            return gate
        q = cmd[5:].strip()
        if not q:
            return "사용법: kis srch {종목코드|종목명}"
        try:
            from kis.kis_srch import build_srch_report

            return build_srch_report(q)
        except KisSessionError as exc:
            return f"한투 srch 실패: {exc}"

    if head == "watch" or lower.startswith("watch "):
        from telegram.commands.kis_watch_cmd import handle_kis_watch

        return handle_kis_watch(cmd if cmd.lower().startswith("watch") else f"watch {cmd}")

    if head == "auto" or lower.startswith("auto "):
        from telegram.commands.kis_auto_cmd import handle_kis_auto

        return handle_kis_auto(cmd if cmd.lower().startswith("auto") else f"auto {cmd}")

    if lower.startswith("recmchart "):
        gate = _require_kis()
        if gate:
            return gate
        parts = cmd.split()
        if len(parts) < 2:
            return "사용법: kis recmchart {조건seq} [종목수] [눌림|추세]"
        from kis.kis_recmchart import run_recmchart
        from trading.recm_scoring import parse_strategy

        seq = parts[1]
        max_n = 30
        strat = "pullback"
        for p in parts[2:]:
            if p.isdigit():
                max_n = int(p)
            elif parse_strategy(p):
                strat = parse_strategy(p) or strat
        try:
            return run_recmchart(seq, max_stocks=max_n, strategy=strat)
        except KisSessionError as exc:
            return str(exc)

    if lower.startswith("buy "):
        gate = _order_gate()
        if gate:
            return gate
        from kis.kis_trading_cmd import handle_kis_buy

        return handle_kis_buy(cmd)

    if lower == "sell":
        gate = _require_kis()
        if gate:
            return gate
        from telegram.commands.kis_sell_cmd import start_kis_auto_sell

        return start_kis_auto_sell(None)

    if lower.startswith("sell "):
        parts = cmd.split()
        gate = _order_gate()
        if gate:
            return gate
        if len(parts) == 2:
            from telegram.commands.kis_sell_cmd import start_kis_auto_sell

            return start_kis_auto_sell(parts[1])
        from kis.kis_trading_cmd import handle_kis_sell

        return handle_kis_sell(cmd)

    if head in ("analyze", "anal") or lower.startswith("analyze ") or lower.startswith("anal "):
        gate = _require_kis()
        if gate:
            return gate
        from kis.kis_anal import analyze_holdings, analyze_symbol

        parts = cmd.split()
        if len(parts) <= 1 or parts[-1].lower() == "pool":
            return analyze_holdings()
        return analyze_symbol(parts[1])

    if lower.startswith("price ") and len(cmd.split()) >= 2:
        gate = _require_kis()
        if gate:
            return gate
        from kis.kis_account import _int
        from kis.kis_quote import inquire_price
        from trading.report_format import section_title

        code = cmd.split()[1]
        payload = inquire_price(code)
        out = payload.get("output") or {}
        from utils.stock_lookup import lookup_stock_name

        name = lookup_stock_name(code.zfill(6)) or out.get("hts_kor_isnm") or code
        pr = _int(out.get("stck_prpr"))
        diff = _int(out.get("prdy_vrss"))
        rate = out.get("prdy_ctrt") or "-"
        return "\n".join(
            [
                *section_title(1, f"한투 현재가 · {name}"),
                f"* {code.zfill(6)} · {pr:,}원 (전일대비 {diff:+,} · {rate}%)",
            ]
        )
    if lower == "price":
        return "사용법: kis price {코드}"

    if lower.startswith("flow ") and len(cmd.split()) == 2:
        gate = _require_kis()
        if gate:
            return gate
        from kis.kis_adapter import to_standard_flow_data
        from trading.smart_score import calculate_smart_score
        from trading.report_format import section_title

        code = cmd.split()[1]
        flow = to_standard_flow_data(code)
        score = calculate_smart_score(flow)
        return "\n".join(
            [
                *section_title(1, f"한투 flow · {flow.label}"),
                f"* smart_score: {score.total}점",
            ]
        )

    if lower.startswith("live ") and len(cmd.split()) == 2:
        gate = _require_kis()
        if gate:
            return gate
        from kis.kis_websocket import fetch_realtime_tick
        from trading.report_format import section_title

        tick = fetch_realtime_tick(cmd.split()[1])
        return "\n".join(
            [
                *section_title(1, f"한투 live · {tick.pdno}"),
                f"* {tick.price:,}원 @ {tick.time}",
            ]
        )

    if lower == "cond":
        gate = _require_kis()
        if gate:
            return gate
        try:
            from kis.kis_condition import list_conditions

            rows = list_conditions()
            lines = ["[한투 조건검색 목록] (실전 · HTS 서버저장)", ""]
            for row in rows:
                seq = row.get("seq", "?")
                nm = row.get("condition_nm") or row.get("cond_nm") or "-"
                lines.append(f"{seq}. {nm}")
            if not rows:
                lines.append("(없음 — HTS [0110] 서버저장 후 재시도)")
            return "\n".join(lines)
        except KisSessionError as exc:
            return str(exc)

    if lower.startswith("recmtotal "):
        gate = _require_kis()
        if gate:
            return gate
        parts = cmd.split()
        if len(parts) < 2:
            return "사용법: kis recmtotal {조건seq} [최대종목수]"
        seq = parts[1]
        max_n = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
        try:
            from kis.kis_recmtotal import run_recmtotal

            return run_recmtotal(seq, max_stocks=max_n)
        except KisSessionError as exc:
            return str(exc)

    if head in _KIWOOM_ONLY or lower.startswith(("start jggs", "stop jggs", "start gdcrs", "stop gdcrs", "start stls")):
        return _unsupported(head, cmd)

    if head in _SHARED_OK or lower.startswith(
        (
            "blacklist ",
            "cooldown ",
            "mxhold ",
            "time ",
            "tpr ",
            "slr ",
            "trst ",
            "rsv ",
            "sched ",
            "schedule ",
            "스케줄 ",
            "weight ",
            "setweight ",
            "params ",
            "setparam ",
            "help",
            "login renewal ",
        )
    ):
        if lower.startswith("login ") and not lower.startswith("login renewal"):
            return "한투 로그인: kis login paper | kis login real (키움 login 과 별도)"
        out = kiwoom_dispatch.dispatch_command(cmd)
        if out is None:
            return None
        return f"[공통·키움 세션 무관]\n{out}"

    if re.match(r"^rank\s", lower):
        return _unsupported("rank", cmd)

    return None