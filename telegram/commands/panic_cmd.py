"""panic 명령 — Panic 시장 패닉 추매 검토 설정·성과·백테스트 + approve 모드 승인(y/n).

  panic                         현재 모드 + 시장별 Panic 성격(투매형/추세 붕괴형/혼합형, 반등 점수)
  panic mode {block|review|approve}  Panic 시장 매수 정책 변경 (기본 review)
  panic perf                    기록된 판정(logs/panic/panic_review.csv)의 1·5·20거래일 수익률 (판정별)
  panic bt [조건식번호] [종목수] 과거 지수 -3% 급락일 백테스트 (생략 시 보유 종목, 기본 20종목)
approve 모드: auto buy·watch buy 리포트 뒤 [ADD] 추매 승인 종목 승인 대기 (AI 전문가 그룹 검토 표시)
             → y 전체 매수 / 번호 해당 종목만 / n 취소 (5분)
"""

from __future__ import annotations

import threading
from dataclasses import replace

from api.ka10172 import fetch_condition_stocks
from telegram.commands.recm_cmd import start_locked
from telegram.confirm_select import NO_INPUTS, YES_INPUTS, normalize_confirm_text, parse_selection, pick, selection_hint
from telegram.tel_send import send_message
from trading import auto_sell, panic_review
from trading.auto_buy import AutoBuyError
from trading.expert_review import review_orders
from trading.market_analyzer import get_market_status
from trading.portfolio_manager import get_portfolio
from utils.condition_names import condition_label
from utils.helpers import login_host as _host
from utils.settings import PANIC_MODES, get_auto_sell_settings, get_panic_mode, set_panic_mode

BT_DEFAULT_STOCKS = 20
BT_MAX_STOCKS = 40
_MODE_TEXT = {
    "block": "block — Panic 시장 매수 차단 (패닉 추매 검토 안 함, 기존 동작)",
    "review": "review — 패닉 추매 판정만 리포트에 노출 · 주문 없음 (기본)",
    "approve": "approve — [ADD] 추매 승인 종목만 텔레그램 y 승인 후 매수 (5분 미응답 자동 취소)",
}

USAGE = (
    "사용법:\n"
    "  panic — 현재 모드 + 시장별 패닉 성격(투매형 / 추세 붕괴형 / 혼합형 · 반등 점수)\n"
    "  panic mode {block|review|approve} — Panic 시장 매수 정책 (기본 review: 판정만 노출, 주문 없음)\n"
    "  panic perf — 기록된 패닉 추매 판정의 1·5·20거래일 수익률 (판정별)\n"
    f"  panic bt [조건식번호] [종목수] — 과거 지수 -3% 급락일 판정 백테스트 (생략 시 보유 종목, 기본 {BT_DEFAULT_STOCKS}종목)"
)


def handle_panic(command: str) -> str:
    parts = command.strip().lstrip("/").split()
    sub = parts[1].lower() if len(parts) > 1 else ""
    if not sub:
        return _handle_status()
    if sub == "mode":
        return _handle_mode(parts[2] if len(parts) == 3 else "")
    if sub == "perf" and len(parts) == 2:
        return _handle_perf()
    if sub == "bt" and len(parts) <= 4:
        return _handle_bt(parts[2:])
    return USAGE


def _handle_status() -> str:
    lines = [f"패닉 추매 모드: {_MODE_TEXT[get_panic_mode()]}"]
    host = _host()
    if not host:
        return "\n".join(lines + ["(로그인 후 시장별 패닉 성격을 보여줍니다)"])
    markets = get_market_status(host)
    if not markets:
        return "\n".join(lines + ["시황 조회 실패"])
    for st in markets.values():
        if st.panic:
            lines += panic_review.market_header_lines([st])
            if st.panic_profile:
                lines += [f"    {c}" for c in st.panic_profile.checks]
        else:
            lines.append(f"{st.icon} [시황] {st.kr_name} {st.state} ({st.change_pct:+.1f}%) — Panic 아님 (일반 매수 기준)")
    if panic_review.has_pending():
        lines.append("> [대기] 패닉 추매 승인 대기 중 — y 매수 / n 취소")
    return "\n".join(lines)


def _handle_mode(raw: str) -> str:
    if not raw:
        return f"현재: {_MODE_TEXT[get_panic_mode()]}\n변경: panic mode {{{'|'.join(PANIC_MODES)}}}"
    mode = set_panic_mode(raw)
    if mode is None:
        return f"모드는 {', '.join(PANIC_MODES)} 중 하나로 입력하세요. (입력: {raw})"
    if mode != "approve":
        cleared = panic_review.clear_pending()
        if cleared:
            send_message(f"모드 변경으로 패닉 추매 승인 대기 {len(cleared.orders)}건을 취소했습니다.")
    return f"패닉 추매 모드 변경: {_MODE_TEXT[mode]}"


def _handle_perf() -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."

    def _job() -> None:
        send_message(panic_review.panic_performance(host, progress=lambda m: print(m, flush=True)))

    busy = start_locked("panicperf", _job)
    return busy or "패닉 추매 판정 성과 집계 중 (기록 종목 일봉으로 1·5·20거래일 수익률 계산)"


def _handle_bt(args: list[str]) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다."
    if not all(a.isdigit() for a in args):
        return USAGE
    cond_seq = args[0] if args else ""
    max_stocks = min(int(args[1]), BT_MAX_STOCKS) if len(args) == 2 else BT_DEFAULT_STOCKS

    def _job() -> None:
        if cond_seq:
            stocks = fetch_condition_stocks(cond_seq)[:max_stocks]
            target = condition_label(cond_seq)
        else:
            stocks = [(p.code, p.name) for p in get_portfolio(host).positions.values()][:max_stocks]
            target = "보유 종목"
        if not stocks:
            send_message(f"[패닉 추매 백테스트] {target} 대상 종목이 없습니다.")
            return
        send_message(panic_review.run_panic_backtest(host, stocks, on_status=send_message))

    busy = start_locked("panicbt", _job)
    target = condition_label(cond_seq) if cond_seq else "보유 종목"
    return busy or (
        f"[패닉 추매 백테스트] 시작 — {target} 최대 {max_stocks}종목 · 최근 1년 지수 -3% 급락일마다 판정 "
        "→ 5·20거래일 수익률 (급락일별 시장 수급 조회 포함, 수 분 소요)"
    )


# ---------------------------------------------------------------------------
# approve 모드 승인
# ---------------------------------------------------------------------------


def offer_pending(pending: panic_review.PanicPending | None) -> None:
    """auto buy·watch buy 리포트 직후 호출. approve 모드·장중에만 승인 대기를 연다.
    모의 · auto trade auto 이면 y 없이 즉시 매수 집행."""
    if pending is None:
        return
    if auto_sell.has_pending():
        send_message("Auto Sell 승인 대기 중이라 패닉 추매 승인 대기는 열지 않았습니다. 매도 승인 처리 후 다시 실행해 주세요.")
        return
    if get_panic_mode() != "approve" or not pending.orders:
        return
    timeout = get_auto_sell_settings()["confirm_timeout_sec"]
    review = review_orders(panic_review.review_items(pending), context="소속 시장 Panic (투매형) — 패닉 추매 검토")
    from trading.auto_gemini import apply_review_to_panic
    from utils.settings import get_auto_buy_settings, require_trade_confirm

    mode = str(get_auto_buy_settings().get("panic_gemini_action", "soft") or "soft")
    kept, excluded = apply_review_to_panic(pending.orders, review, mode)
    pending = replace(pending, orders=kept, gemini_excluded=excluded)
    if not pending.orders:
        send_message(
            "패닉 추매 AI soft 제외 후 승인 대상이 없습니다. "
            + (f"(AI제외 {len(excluded)}건)" if excluded else "")
        )
        return
    if not require_trade_confirm():
        from utils.account import get_trading_mode_label

        send_message(
            f"[{get_trading_mode_label()}] 자동매매 — 패닉 추매 {len(pending.orders)}종목 y 승인 생략, 주문 전송합니다."
        )
        threading.Thread(target=_execute, args=(pending,), name="panic-auto", daemon=True).start()
        return
    if panic_review.set_pending(pending, timeout, _on_expire):  # 검토가 끝난 뒤 승인 시간을 잰다
        hint = selection_hint(len(pending.orders), "매수")
        send_message(panic_review.pending_prompt(pending, timeout, review=review, hint=hint))


def _on_expire(pending: panic_review.PanicPending) -> None:
    names = ", ".join(o.label for o in pending.orders)
    send_message(f"패닉 추매 승인 대기 시간이 지나 {len(pending.orders)}건을 자동 취소했습니다. ({names})")


def handle_panic_confirmation(text: str) -> bool:
    """패닉 추매 승인 대기 중 입력 처리. True 면 여기서 끝, False 면 평소 처리를 계속한다.
    y = 전체 · 번호 = 해당 종목만 매수하고 나머지 취소 · n = 전체 취소."""
    norm = normalize_confirm_text(text)
    if not panic_review.has_pending():
        if norm in YES_INPUTS and panic_review.recently_expired() and not auto_sell.has_pending():
            send_message("승인 시간이 지나 패닉 추매 대기가 이미 취소됐습니다. auto buy 로 다시 실행해 주세요.")
            return True
        return False
    snapshot = panic_review.pending_snapshot()
    sel = parse_selection(text, len(snapshot.orders) if snapshot else 0)
    if sel.kind == "invalid":
        send_message(f"{sel.error} (패닉 추매 대기는 유지됩니다)")
        return True
    if sel.kind in ("all", "pick"):
        pending = panic_review.take_pending()
        if pending is None:
            send_message("승인 시간이 지나 패닉 추매 대기가 이미 취소됐습니다.")
            return True
        chosen, rest = pick(pending.orders, sel)
        if sel.kind == "all":
            chosen = [o for o in chosen if not getattr(o, "y_excluded", False)]
            rest = rest + [o for o in pending.orders if getattr(o, "y_excluded", False)]
        if not chosen:
            send_message("선택한 번호의 패닉 추매 대기가 없거나 y제외만 남아 전체를 취소했습니다.")
            return True
        tail = f" · 나머지 {len(rest)}건 취소 ({', '.join(o.label for o in rest)})" if rest else ""
        send_message(
            f"승인 확인 — 패닉 추매 {len(chosen)}종목 주문을 전송합니다. ({', '.join(o.label for o in chosen)}){tail}"
        )
        selected = replace(pending, orders=chosen)
        threading.Thread(target=_execute, args=(selected,), name="panic-exec", daemon=True).start()
        return True
    if sel.kind == "cancel" or norm in NO_INPUTS:
        pending = panic_review.clear_pending()
        send_message(f"패닉 추매를 취소했습니다. (대기 {len(pending.orders) if pending else 0}건 해제)")
        return True
    # 애매한 입력은 대기 유지 (원문 재전송·편집 잔여 등)
    send_message(
        "패닉 추매 승인 대기 중입니다.\n"
        "실행: y (또는 예·네·번호) · 취소: n"
    )
    return True


def _execute(pending: panic_review.PanicPending) -> None:
    host = _host()
    if not host:
        send_message("패닉 추매 취소: 로그인 세션이 없습니다.")
        return
    try:
        results = panic_review.execute_pending(host, pending)
    except AutoBuyError as exc:
        send_message(f"패닉 추매 취소: {exc}")
        return
    except Exception as exc:
        send_message(f"패닉 추매 중 오류: {exc}")
        return
    send_message("\n".join(panic_review.execution_lines(results)))
