"""auto 명령 — recmtotal 기준 자동 매수 + 자동 손절.

  auto buy                                 D+2 추정예수금 전액 · 조건 0,1,2,3,4
  auto buy {투자금액} [조건식번호] [news]  recmtotal 총점 min_score↑ 종목을 순위대로 예산 순차 매수, 접수 즉시 손절가 감시 등록
  auto buy max [조건식번호] [news]         예수금 전액 (조건 생략 시 0,1,2,3,4)
  auto score [점수]                        종합 점수 매수 하한 조회·변경 (auto_buy.min_score, 0~100)
  auto trade [confirm|auto]                자동 매수·매도 수동승인/자동집행 (모의는 항상 자동)
  auto review                              보유 auto 포지션 Gemini 장중 리뷰 (주문 없음)
  auto sell [종목코드|종목명] [news]       매도 관점 종합 점수 진단 → 승인(y) 또는 자동집행 후 시장가 매도 (sell_cmd)
  auto list                                자동 손절 감시 중인 종목
  auto guard                               연패 워밍업 가드 상태
  auto del {종목코드}                      감시 해제 (보유 주식은 그대로)
  auto purge {종목코드|종목명}             거래정지 등 강제 로컬 제외 (감시·분할·블랙리스트)
  auto frac [reset {종목코드}]             3분할 매매 진행률 조회·초기화 (fractional_manager)
앞의 '/' 는 있어도 없어도 된다 (/auto buy 1000000).
news: AI 뉴스·공시 점수 합성 — buy 는 총점 ±30·치명적 악재 0점 차단, sell 은 악재 점수만큼 위험 트랙 가산.
"""

from __future__ import annotations

from telegram.commands.news_flag import pop_news_flag
from telegram.commands.panic_cmd import offer_pending
from telegram.commands.recm_cmd import start_locked
from telegram.tel_send import send_message
from trading import auto_stop
from trading.auto_buy import (
    AutoBuyError,
    available_deposit,
    fit_budget_to_deposit,
    format_report,
    is_max_deposit_mode,
    market_closed_reason,
    run_auto_buy,
)
from trading.total_score import weights_text
from trading.fractional_manager import MAX_STEP, badge, manager as fractional
from trading.safety_guard import format_warmup_status, warmup_status
from telegram.commands.sell_cmd import handle_auto_sell
from utils import session
from utils.condition_names import condition_label
from utils.settings import (
    auto_trade_status_text,
    get_auto_buy_settings,
    set_auto_buy_min_score,
    set_auto_trade_confirm,
)

MIN_BUDGET = 10_000
DEFAULT_MAX_COND = "0,1,2,3,4"
_MAX_BUDGET_TOKENS = frozenset({"max", "all", "전액", "최대"})

USAGE = (
    "사용법:\n"
    "  auto / auto buy — D+2 추정예수금 전액 · 조건 0 1 2 3 4\n"
    "  auto buy {투자금액} [조건식번호] [news] — recmtotal 총점 매수하한↑ 종목을 점수 순위대로 매수 (3분할, 같은 종목은 하루 1회, 총점 70점 초과는 오전·오후 각 1회)\n"
    "    (Gemini 게이트 + 지정가 매수 시점 추적 · 매도 긴급도 등급 정렬 · 리밸런스 우량보호)\n"
    "    예: auto · auto buy · auto buy 1000000 · auto buy max · auto buy news\n"
    "  auto score — 종합 점수 매수 하한 조회 · auto score {0~100} — 변경 (예: auto score 50)\n"
    "  auto trade — 자동매매 승인 모드 조회 · auto trade confirm|auto — 수동승인/자동집행 변경\n"
    "    (모의투자는 설정과 무관하게 y 없이 자동 집행 · 실전만 confirm/auto 적용)\n"
    "  auto review — 보유 포지션 Gemini 장중 리뷰 (주문 없음 · 정기 보유 점검 일정)\n"
    "  auto sell [종목코드|종목명] [news] — 매도 종합 점수 진단, 승인(y) 또는 자동집행 후 시장가 매도 (생략 시 전체)\n"
    "  news — AI 뉴스·공시 반영 (buy: 총점 ±30·치명적 악재 차단 / sell: 악재 점수만큼 위험 가산)\n"
    "  auto list — 자동 손절 감시 종목\n"
    "  auto guard — 연패 워밍업 가드 상태 (쿨다운 해제 후 축소 비중)\n"
    "  auto del {종목코드} — 자동 손절 감시 해제\n"
    "  auto purge {종목코드|종목명} — 거래정지 등 강제 로컬 제외 (감시·분할·블랙리스트 · 증권사 잔고는 유지)\n"
    "  auto frac — 3분할 매수·매도 진행률 (auto frac reset {종목코드} 로 초기화)"
)


def parse_amount(raw: str) -> int | None:
    text = raw.replace(",", "").replace("원", "").strip()
    return int(text) if text.isdigit() else None


def _normalize_auto_command(command: str) -> str:
    """텔레그램 특수공백·autobuy 붙여쓰기 정규화 → 'auto …'."""
    import re

    text = command.strip().lstrip("/")
    text = re.sub(r"[\s\u00a0\u3000\u200b]+", " ", text).strip()
    low = text.lower()
    if low == "autobuy" or low.startswith("autobuy "):
        text = "auto buy" + text[7:]
    return text


def handle_auto(command: str, *, defer_if_busy: bool = False) -> str:
    normalized = _normalize_auto_command(command)
    parts, news = pop_news_flag(normalized.split())
    # 'auto' 만 / 'auto news' → 최대 예수금 매수 (사용법 대신 실행)
    if len(parts) == 1 and parts[0].lower() == "auto":
        return _handle_buy([], news, defer_if_busy=defer_if_busy)
    sub = parts[1].lower() if len(parts) > 1 else ""
    if sub == "buy":
        return _handle_buy(parts[2:], news, defer_if_busy=defer_if_busy)
    if sub in ("score", "min", "minscore", "min_score") and len(parts) <= 3:
        return _handle_score(parts[2] if len(parts) == 3 else None)
    if sub in ("trade", "confirm", "승인", "자동매매") and len(parts) <= 3:
        # auto trade | auto trade auto|confirm | auto confirm [auto|confirm]
        return _handle_trade(parts[2] if len(parts) == 3 else None)
    if sub in ("review", "adv", "advisor") and len(parts) == 2:
        return _handle_review()
    if sub == "sell" and len(parts) <= 3:
        return handle_auto_sell(parts[2] if len(parts) == 3 else None, news=news)
    if sub == "list" and len(parts) == 2:
        return _handle_list()
    if sub in ("guard", "warmup", "안전") and len(parts) == 2:
        return format_warmup_status()
    if sub in ("del", "remove") and len(parts) == 3:
        return _handle_del(parts[2])
    if sub in ("purge", "force", "강제삭제", "강제제외") and len(parts) == 3:
        return _handle_purge(parts[2])
    if sub == "frac" and len(parts) == 2:
        return _handle_frac()
    if sub == "frac" and len(parts) == 4 and parts[2].lower() == "reset":
        return _handle_frac_reset(parts[3])
    return USAGE


def _handle_score(raw: str | None) -> str:
    """auto score — 조회 / auto score 50 — 매수 하한 변경."""
    current = get_auto_buy_settings()["min_score"]
    if raw is None or not str(raw).strip():
        return (
            f"auto buy 종합 점수 매수 하한: {current}점\n"
            f"> 변경: auto score {{0~100}} (예: auto score 50) · 자동매수 최소 점수(설정: auto_buy.min_score)"
        )
    text = str(raw).strip().replace("점", "")
    if not text.isdigit():
        return f"점수는 0~100 정수로 입력하세요. (입력: {raw})\n> 예: auto score 50"
    try:
        after = set_auto_buy_min_score(int(text))
    except ValueError as exc:
        return f"[오류] {exc}\n> 예: auto score 50"
    return f"auto buy 매수 하한 변경: {current}점 → {after}점 (즉시 반영)"


def _handle_trade(raw: str | None) -> str:
    """auto trade — 조회 / auto trade confirm|auto — 수동승인·자동집행 변경."""
    if raw is None or not str(raw).strip():
        return auto_trade_status_text()
    after = set_auto_trade_confirm(raw)
    if after is None:
        return (
            f"모드는 confirm(수동 승인) 또는 auto(자동 집행) 로 입력하세요. (입력: {raw})\n"
            f"> 예: auto trade auto · auto trade confirm"
        )
    label = "자동 집행 (y 생략)" if after == "auto" else "수동 승인 (y/번호)"
    return f"자동매매 승인 변경: {label}\n{auto_trade_status_text()}"


def _handle_review() -> str:
    host = session.get_host_url()
    if not host or not session.get_token():
        return "로그인이 필요합니다."

    def _job() -> None:
        try:
            from trading.auto_position_advisor import run_review

            send_message(run_review(host).format())
        except Exception as exc:
            send_message(f"[자동 점검] 실패: {exc}")

    busy = start_locked("autoreview", _job)
    if busy:
        return busy
    return "자동 점검 시작 — 보유 포지션 Gemini 점검 (주문 없음)"


def _log_progress(message: str) -> None:
    """recmtotal 단계 안내는 콘솔에만 남기고 텔레그램으로는 보내지 않는다."""
    text = str(message or "").strip()
    if text:
        print(text, flush=True)


def _handle_buy(args: list[str], news: bool = False, *, defer_if_busy: bool = False) -> str:
    cfg = get_auto_buy_settings()
    use_max_deposit = False
    if not args:
        # auto buy / auto buy news → 예수금 전액 · 조건 0,1,2,3,4
        use_max_deposit = True
        cond_raw = DEFAULT_MAX_COND
    elif args[0].lower() in _MAX_BUDGET_TOKENS:
        use_max_deposit = True
        cond_raw = " ".join(args[1:]) if len(args) > 1 else DEFAULT_MAX_COND
    else:
        budget = parse_amount(args[0])
        if budget is None:
            return f"투자금액은 숫자로 입력하세요. (입력: {args[0]})\n{USAGE}"
        if budget < MIN_BUDGET:
            return f"투자금액은 {MIN_BUDGET:,}원 이상으로 입력하세요."
        # 조건식: 생략 | "0,1,2,3,4" | "0" "1" "2" (공백·콤마 모두)
        cond_raw = " ".join(args[1:]) if len(args) > 1 else cfg["cond_seq"]

    try:
        from api.condition_catalog import condition_labels, parse_cond_seq_list

        cond_seqs = parse_cond_seq_list(cond_raw)
    except ValueError as exc:
        return f"{exc}\n{USAGE}"
    cond_seq = ",".join(cond_seqs)

    host = session.get_host_url()
    if not host or not session.get_token():
        return "로그인이 필요합니다."
    closed = market_closed_reason()
    if closed:
        return f"자동매수 거부: {closed}"
    fit_note = ""
    try:
        if use_max_deposit:
            deposit = available_deposit(host)
            budget = deposit
            if budget < MIN_BUDGET:
                return (
                    f"자동매수 취소: D+2 추정예수금 {deposit:,}원이 "
                    f"최소 투자금액 {MIN_BUDGET:,}원 미만입니다."
                )
        else:
            requested = budget
            budget, deposit = fit_budget_to_deposit(host, budget, min_budget=MIN_BUDGET)
            if budget < requested:
                fit_note = f"\n[예산 조정] 요청 {requested:,}원 → D+2 예수금 {deposit:,}원"
    except AutoBuyError as exc:
        return f"자동매수 취소: {exc}"
    except Exception as exc:
        return f"자동매수 취소: 예수금 조회 중 오류 — {exc}"

    def _job() -> None:
        try:
            result = run_auto_buy(host, budget, cond_seq, progress=_log_progress, news=news)
        except AutoBuyError as exc:
            send_message(f"자동매수 취소: {exc}")
            return
        send_message(format_report(result))
        offer_pending(result.panic_pending)

    busy = start_locked("autobuy", _job, defer_if_busy=defer_if_busy)
    if busy:
        return busy
    wu = warmup_status()
    warmup_note = (
        f"\n[연패 워밍업] 활성 — 잔여 {wu['remaining']}회 · 진입 비중 {wu['scale'] * 100:.0f}%"
        if wu["active"]
        else ""
    )
    budget_note = "최대 예수금" if use_max_deposit else f"{budget:,}원"
    max_dep = use_max_deposit or is_max_deposit_mode(budget, deposit, cfg)
    split_note = (
        f"최대예수금 모드 — {MAX_STEP}분할 (타겟의 1/{MAX_STEP}씩, 같은 종목은 하루 1회, 총점 70점 초과는 오전·오후 각 1회)"
        if max_dep
        else f"{MAX_STEP}분할 매수 (종목별 타겟 예산의 1/{MAX_STEP}씩, 평가 500만원 이하면 최대 7회)"
    )
    return (
        f"자동매수 시작 — {condition_labels(cond_seqs) if len(cond_seqs) > 1 else condition_label(cond_seqs[0])}"
        f" · 조건 {cond_seq} · 예산 {budget_note} (D+2 추정예수금 {deposit:,}원){warmup_note}{fit_note}\n"
        "시황 게이트(소속 시장 패닉장 → 일반 매수 차단 · 약세장은 계좌 주식비중·종목배정 완화 적용"
        f"{'' if cfg['panic_mode'] == 'block' else ' · 패닉장은 패닉 추매 검토만 (panic mode ' + cfg['panic_mode'] + ')'}) → "
        f"recmtotal({weights_text()}{' + AI 뉴스' if news else ''}) 최대 {cfg['max_stocks']}종목 채점 → "
        f"{cfg['min_score']}점 이상 1순위부터 {split_note} → 접수 즉시 손절가 자동 감시 (종목당 약 6초"
        + (", 뉴스 분석 최대 약 2분 추가 · 치명적 악재 종목 0점 차단)" if news else ")")
    )


def _handle_list() -> str:
    entries = auto_stop.list_stops()
    if not entries:
        return "자동 청산 감시 종목이 없습니다."
    try:
        from trading.exit_policy import confirm_sec, tp_confirm_sec

        stop_keep = int(confirm_sec())
        tp_keep = int(tp_confirm_sec())
        keep_note = f" · 손절 유지 확인 {stop_keep}초 · 익절 유지 확인 {tp_keep}초"
    except Exception:
        keep_note = ""
    lines = [
        f"* 자동 청산 감시 {len(entries)}종목 ({auto_stop.POLL_INTERVAL_SEC}초 주기 · 변동성(ATR) 손절 / 1차 익절·2차 익절 / 트레일링{keep_note})"
    ]
    for e in entries:
        state = "보유" if e.status == auto_stop.STATUS_HELD else "체결 대기"

        def pct(v: int) -> str:
            return f"{(v / e.entry_price - 1) * 100:+.1f}%" if e.entry_price else "-"

        tp = f" · 익절 {e.tp1:,}({pct(e.tp1)})/{e.tp2:,}({pct(e.tp2)})" if e.tp1 else ""
        lines.append(
            f"- {e.stk_nm}({e.stk_cd}) {e.qty:,}주 · 평단 {e.entry_price:,} · 손절가 {e.stop_price:,}원 ({pct(e.stop_price)})"
            f"{tp} · {e.stage_text} · {state} · {e.registered_at[5:16].replace('T', ' ')} 등록"
            + (" (잔고 동기화)" if e.source == "sync" else "")
        )
    return "\n".join(lines)


def _handle_del(code: str) -> str:
    from utils.settings import get_exit_policy

    entry = auto_stop.remove_stop(code)
    if not entry:
        return f"{code} 은(는) 자동 청산 감시 목록에 없습니다. (auto list 로 확인)"
    note = (
        "\n※ 전 종목 보호 정책이 켜져 있어 1분 안에 평단 기준으로 다시 등록됩니다. "
        "거래정지·영구 제외는 auto purge {종목} 또는 blacklist add 를 쓰세요."
        if get_exit_policy().get("cover_all_holdings", True) else ""
    )
    return f"{entry.stk_nm}({entry.stk_cd}) 자동 청산 감시를 해제했습니다. 보유 주식은 그대로 유지됩니다.{note}"


def _handle_purge(query: str) -> str:
    """거래정지 등 — 증권사 잔고는 두고 로컬 감시·분할·블랙리스트만 강제 정리."""
    from utils.formatters import normalize_stk_cd
    from utils.stock_blacklist import add_code
    from utils.stock_lookup import resolve_stk_cd_query

    code, err = resolve_stk_cd_query(query)
    if err:
        # 종목명 조회 실패해도 6자리면 직접 처리 (거래정지 시 조회 실패 가능)
        raw = normalize_stk_cd(query)
        if len(raw) == 6 and raw.isdigit():
            code = raw
        else:
            return err
    code = normalize_stk_cd(code or query)
    if len(code) != 6 or not code.isdigit():
        return f"종목 코드 6자리를 입력해 주세요. (입력: {query})"

    bits: list[str] = []
    entry = auto_stop.remove_stop(code)
    if entry:
        bits.append(f"자동청산 감시 해제 · {entry.stk_nm}({entry.stk_cd})")
    else:
        bits.append(f"자동청산 감시 없음 · {code}")

    frac = fractional.reset(code, "auto purge")
    if frac:
        bits.append(f"분할상태 초기화 · {frac.label}")
    else:
        bits.append("분할상태 없음")

    try:
        from trading.watchlist_manager import manager as watchlist

        removed = watchlist.remove(code)
        if removed:
            label = f"{removed.name}({removed.code})" if getattr(removed, "name", "") else code
            bits.append(f"관심종목 삭제 · {label}")
    except Exception:
        pass

    ok, msg = add_code(code)
    bits.append(msg if ok else f"블랙리스트: {msg}")

    bits.append(
        "※ 증권사 잔고·미체결은 그대로입니다. 거래정지 해제 후 sell / ccl pend 로 정리하세요."
    )
    return "[자동 정리]\n- " + "\n- ".join(bits)


def _handle_frac() -> str:
    states = fractional.snapshot()
    if not states:
        return f"{MAX_STEP}분할 매매 진행 중인 종목이 없습니다."
    lines = [f"{MAX_STEP}분할 매매 진행 {len(states)}종목"]
    for s in states.values():
        sell = f" · {badge(s.sell_step, '매도')}" if s.sell_step else ""
        lines.append(f"- {s.label} {badge(s.buy_step)}{sell} · 타겟 예산 {s.target_budget:,}원")
        lines += [
            f"   - [대기] {'매수' if p.side == 'buy' else '매도'} {p.qty:,}주 체결 대기 (주문번호 {p.ord_no} → {p.to_step}/{MAX_STEP})"
            for p in s.pending
        ]
    lines.append("초기화: auto frac reset {종목코드} (보유 주식은 그대로)")
    return "\n".join(lines)


def _handle_frac_reset(code: str) -> str:
    state = fractional.reset(code, "사용자 초기화")
    if not state:
        return f"{code} 은(는) 분할 매매 상태가 없습니다. (auto frac 으로 확인)"
    return f"{state.label} 분할 매매 상태를 초기화했습니다. 다음 auto buy 는 1차 진입부터 시작합니다."
