"""auto sell 텔레그램 흐름 — 매도 진단 리포트 → 승인(y/yes) 또는 취소(n/no) → 매도 집행 리포트.

  auto sell [종목코드|종목명] [news]  1단계: recm_sell_total 진단, 70점↑ 3/3(전량) · 60~69점 누적 2/3 · 50~59점 누적 1/3
                              승인 대기 (5분)
                              news: AI 뉴스·공시 악재 점수(음수)의 절댓값을 위험 트랙에 가산
  y / yes (ㅛ)                2단계: 대기 종목 시장가 매도
  n / no (ㅜ)                 대기 취소
승인 대기 중 다른 입력이 오면 대기를 취소한 뒤 그 입력을 평소처럼 처리한다
(뒤늦은 y 가 다른 확인 절차와 섞여 매도가 나가지 않도록).
"""

from __future__ import annotations

import html
import re
import threading

from telegram.commands.recm_cmd import start_locked
from telegram.confirm_select import YES_INPUTS, normalize_confirm_text, parse_selection, pick, selection_hint
from telegram.tel_send import send_html_blocks, send_message
from trading import auto_sell
from trading.ai_news_analyzer import news_line
from trading.auto_buy import market_closed_reason
from trading.auto_sell import AutoSellError, DiagnosisResult, PendingSell, SellExecution
from trading.exit_policy import final_levels_pct
from trading.fractional_manager import MAX_STEP
from trading.market_analyzer import market_panel_html
from trading.portfolio_manager import bp_text
from trading.recm_sell_scoring import (
    HARD_STOP_RETURN_PCT,
    HARD_STOP_RISK,
    TRIGGER,
    WATCH,
    WATCH_HIGH,
    SellOpportunity,
)
from utils import session
from utils.stock_lookup import resolve_stk_cd_query
from utils.tg_format import bold, esc, fold

_DIVIDER = "===================="
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ACCOUNT = re.compile(r"\d{8,}")
_BEARER = re.compile(r"Bearer\s+\S+", re.IGNORECASE)


def _safe_html(text: object, max_len: int = 300) -> str:
    raw = _CTRL.sub("", str(text or ""))
    if max_len > 0 and len(raw) > max_len:
        raw = raw[: max(0, max_len - 3)] + "..."
    return html.escape(raw, quote=False)


def _mask_sensitive(text: object) -> str:
    raw = str(text or "")
    raw = _BEARER.sub("***", raw)
    return _ACCOUNT.sub("***", raw)


def _safe_icon(step: int) -> str:
    try:
        n = int(step)
    except (TypeError, ValueError):
        n = 0
    icon = auto_sell.SELL_ICONS.get(n)
    if icon:
        return icon
    return f"[{max(0, n)}/{MAX_STEP}]"


def _supply_positive(opp: SellOpportunity) -> bool | None:
    net = getattr(opp, "supply_net", None)
    if net is not None:
        try:
            return float(net) > 0
        except (TypeError, ValueError):
            return None
    line = str(getattr(opp, "supply_line", "") or "")
    if not line:
        return None
    return bool(re.search(r"\+\d", line))

# ---------------------------------------------------------------------------
# 명령 처리
# ---------------------------------------------------------------------------


def handle_auto_sell(
    query: str | None,
    news: bool = False,
    *,
    event_check: bool = False,
    defer_if_busy: bool = False,
) -> str:
    host = session.get_host_url()
    if not host or not session.get_token():
        return "로그인이 필요합니다."
    code = None
    if query:
        code, err = resolve_stk_cd_query(query, host=host)
        if err or not code:
            return f"Auto Sell 취소: {err or f'종목을 찾을 수 없습니다 ({query})'}"

    def _job() -> None:
        from utils.settings import require_trade_confirm

        try:
            result = auto_sell.run_diagnosis(
                host, code, progress=send_message, on_expire=_on_expire, news=news, event_check=event_check
            )
        except AutoSellError as exc:
            send_message(f"Auto Sell 취소: {exc}")
            return
        send_html_blocks(format_diagnosis(result))
        maybe_auto_execute_pending(host, result, label="Auto Sell")

    busy = start_locked("autosell", _job, defer_if_busy=defer_if_busy)
    if busy:
        return busy
    from utils.settings import require_trade_confirm

    closed = market_closed_reason()
    note = f"\n장 시간 외라 진단만 합니다 ({closed})" if closed else ""
    if news:
        note += "\n* AI 뉴스·공시 분석 포함 (최대 약 2분 추가) — 악재 점수만큼 위험 트랙 가산"
    if news or event_check:
        note += "\n* 재료 일정 점검 포함 — 재료 소멸(Sell on News) 종목은 최소 1/3 비중 축소"
    approve = "승인(y) 후 시장가 매도" if require_trade_confirm() else "자동 집행(y 생략) 후 시장가 매도"
    return (
        f"Auto Sell 진단 시작 — {code or '보유 전 종목'} 잔고·시세 대조 후 듀얼 트랙 분석 (종목당 약 3초)\n"
        f"익절 트랙(저항·과열·목표 수익률·이익 보존) / 위험 트랙(시황·섹터 상대 강도·1/5/20/60일 수급 패턴·손실 가속·지지 이탈·음봉 거래량, 비중 10%↑ ×1.2) 각 100점 → "
        f"어느 한쪽 {TRIGGER}점 이상 · 절대 손절(수익률 {HARD_STOP_RETURN_PCT:g}% 이하 + 위험 {HARD_STOP_RISK}점 이상) · "
        f"최후 손절선(수익률 -{final_levels_pct()[0]:g}% 이하) · 최종 익절선(수익률 +{final_levels_pct()[1]:g}% 이상)은 3/3(전량), "
        f"{WATCH_HIGH}~{TRIGGER - 1}점은 누적 2/3, {WATCH}~{WATCH_HIGH - 1}점은 누적 1/3(최소 1주)까지 "
        f"이미 판 수량을 뺀 만큼 {approve}{note}"
    )


def _on_expire(orders: list[PendingSell]) -> None:
    names = ", ".join(o.label for o in orders)
    send_message(f"Auto Sell 승인 대기 시간이 지나 매도 대기 {len(orders)}건을 자동 취소했습니다. ({names})")


def maybe_auto_execute_pending(host: str, result: DiagnosisResult, *, label: str = "Auto Sell") -> None:
    """모의 · auto trade auto 이면 진단 직후 y 없이 매도 집행. 호출 전에 format_diagnosis 를 보낸 뒤 쓴다."""
    from utils.settings import require_trade_confirm

    if require_trade_confirm() or result.closed or not result.pending or not auto_sell.has_pending():
        return
    from utils.account import get_trading_mode_label

    orders = auto_sell.take_pending()
    if not orders:
        return
    send_message(
        f"[{get_trading_mode_label()}] 자동매매 — y 승인 생략, {len(orders)}종목 시장가 매도 집행합니다. ({label})"
    )
    try:
        execs = auto_sell.execute_pending(host, orders)
    except AutoSellError as exc:
        send_message(f"{label} 자동 집행 취소: {exc}")
        return
    except Exception as exc:
        send_message(f"{label} 자동 집행 오류: {exc}")
        return
    send_message(format_execution(execs))


def handle_sell_confirmation(text: str, *, other_pending: bool = False) -> bool:
    """승인 대기 중 입력 처리. True 면 이 입력은 여기서 끝, False 면 평소 명령 처리를 계속한다.
    y = 전체 매도 · 번호(1 / 1,3 / 1-2) = 해당 종목만 매도하고 나머지 취소 · n = 전체 취소."""
    norm = normalize_confirm_text(text)
    if not auto_sell.has_pending():
        if norm in YES_INPUTS and not other_pending and auto_sell.recently_expired():
            send_message("승인 시간이 지나 매도 대기가 이미 취소됐습니다. auto sell 로 다시 진단해 주세요.")
            return True
        return False

    sel = parse_selection(text, len(auto_sell.pending_snapshot()))
    if sel.kind == "invalid":
        send_message(f"{sel.error} (매도 대기는 유지됩니다)")
        return True
    if sel.kind in ("all", "pick"):
        orders = auto_sell.take_pending()
        if not orders:
            send_message("승인 시간이 지나 매도 대기가 이미 취소됐습니다. auto sell 로 다시 진단해 주세요.")
            return True
        chosen, rest = pick(orders, sel)
        if sel.kind == "all":
            blocked = [o for o in chosen if o.y_excluded]
            chosen = [o for o in chosen if not o.y_excluded]
            rest = list(rest) + blocked
        if not chosen:
            send_message(
                "선택한 매도가 없습니다."
                + (" (AI REJECT 종목은 y 전체승인에서 제외 — 번호로 선택)" if rest else "")
            )
            return True
        names = ", ".join(o.label for o in chosen)
        tail = f" · 나머지 {len(rest)}건 취소 ({', '.join(o.label for o in rest)})" if rest else ""
        send_message(f"승인 확인 — {len(chosen)}종목 시장가 매도 주문을 전송합니다. ({names}){tail}")
        threading.Thread(target=_execute, args=(chosen,), name="autosell-exec", daemon=True).start()
        return True
    if sel.kind == "cancel":
        orders = auto_sell.clear_pending()
        send_message(f"Auto Sell 매도를 취소했습니다. (대기 {len(orders)}건 해제)")
        return True
    orders = auto_sell.clear_pending()
    if orders:
        send_message(f"승인(y) 대신 다른 입력이 들어와 Auto Sell 매도 대기 {len(orders)}건을 취소했습니다.")
    return False


def _execute(orders: list[PendingSell]) -> None:
    host = session.get_host_url()
    if not host or not session.is_logged_in():
        send_message("Auto Sell 매도 취소: 로그인 세션이 없습니다.")
        return

    def on_fail(ex: SellExecution) -> None:
        send_message(f"[Auto Sell] {ex.order.label} {ex.error}")

    try:
        execs = auto_sell.execute_pending(host, orders, on_fail=on_fail)
    except AutoSellError as exc:
        send_message(f"Auto Sell 매도 취소: {exc}")
        return
    except Exception as exc:
        send_message(f"Auto Sell 매도 중 오류: {exc}")
        return
    send_message(format_execution(execs))


# ---------------------------------------------------------------------------
# 1단계 리포트
# ---------------------------------------------------------------------------


def _return_line(h: auto_sell.Holding, opp: SellOpportunity) -> str:
    ret = opp.return_pct
    if ret is not None and opp.price and getattr(h, "avg_price", None):
        from utils.trade_costs import net_return_pct

        net = net_return_pct(h.avg_price, opp.price)
        head = f"수익률: 명목 {ret:+.1f}% · 세후 {net:+.1f}% ({opp.price:,}원)"
    elif ret is not None:
        head = f"수익률: 명목 {ret:+.1f}% ({opp.price:,}원)"
    else:
        head = f"현재가: {opp.price:,}원 (평단 정보 없음)"
    weight = f" · 비중 {bp_text(opp.weight_bp)}" if opp.weight_bp is not None else ""
    return f"- {head} / 보유 {h.qty:,}주{weight}"


def _eval_line(opp: SellOpportunity) -> str:
    return f"* 평가: 위험 {opp.risk_score}점 / 익절 {opp.profit_score}점"


def _reason_lines(opp: SellOpportunity) -> list[str]:
    """점수를 받은 신호(+0점 판정 노트)만 (위험 → 익절, 점수 큰 순)."""
    hits = sorted((s for s in opp.risk if s.shown), key=lambda s: -s.points)
    hits += sorted((s for s in opp.profit if s.shown), key=lambda s: -s.points)
    lines: list[str] = []
    for s in hits:
        lines.append(f" - [{s.tag}] {s.text}" + (f" (+{s.points}점)" if s.points > 0 else ""))
        if s.sub:
            lines.append(f"   > {s.sub}")
    if not any(s.sub for s in hits) and opp.supply_line:
        lines.append(f" - 수급 추이 (외인+기관 누적)")
        lines.append(f"   > {opp.supply_line}")
    return ["[사유 요약]", *lines] if lines else []


def _detail_lines(opp: SellOpportunity) -> list[str]:
    """펼쳐 보기용: 트랙별 전체 항목의 판정 근거 (미해당·데이터 없음 포함)."""
    lines = ["[상세 근거]"]
    for name, score, signals in (("위험", opp.risk_score, opp.risk), ("익절", opp.profit_score, opp.profit)):
        lines.append(f"[{name} 트랙 {score}점]")
        for s in signals:
            cap = f"/{s.max_points}" if s.max_points else ""
            lines.append(f"- {s.tag} {s.points}{cap}점 — {s.check}")
    floor_pct, take_pct = final_levels_pct()
    if opp.company_risk:
        lines.append("> 절대 손절: 업종은 버티는데 종목만 급락 (개별 악재 의심)")
    elif opp.floor_stop:
        lines.append(f"> 최후 손절선: 수익률 {opp.return_pct:+.1f}% ≤ -{floor_pct:g}% (위험 점수와 무관하게 전량)")
    elif opp.hard_stop:
        lines.append(
            f"> 절대 손절: 수익률 {opp.return_pct:+.1f}% ≤ {HARD_STOP_RETURN_PCT:g}% · "
            f"위험 {opp.risk_score}점 ≥ {HARD_STOP_RISK}"
        )
    if opp.hard_take:
        lines.append(f"> 최종 익절선: 수익률 {opp.return_pct:+.1f}% ≥ +{take_pct:g}% (점수와 무관하게 전량)")
    if opp.sector_capped:
        lines.append(
            f"> 섹터 동반 하락: 위험 {opp.risk_score}점 ≥ {TRIGGER} 이지만 "
            "시황성 하락이라 전량 대신 2/3 비중 축소"
        )
    return lines


def _stock_block(h: auto_sell.Holding, opp: SellOpportunity, blocked: str = "") -> str:
    """HTML 블록: 요약 + 접기 인용(상세)."""
    verdict = opp.verdict
    name = _CTRL.sub("", _mask_sensitive(h.name))
    code = _CTRL.sub("", _mask_sensitive(h.code))
    if len(name) > 40:
        name = name[:37] + "..."
    label = f"{name}({code})" if name else code
    blocked = _CTRL.sub("", _mask_sensitive(blocked))
    if len(blocked) > 80:
        blocked = blocked[:77] + "..."
    if verdict == "데이터 오류":
        return (
            f"{bold(f'[ERR] 데이터 오류 — {label}')}\n"
            f"{_safe_html('* 사유: ' + _mask_sensitive(opp.error) + ' -> 진단 스킵')}"
        )
    if verdict == "진단 실패":
        return (
            f"{bold(f'[ERR] 진단 실패 — {label}')}\n"
            f"{_safe_html('* 사유: ' + _mask_sensitive(opp.error) + ' -> 매도 대상 제외')}"
        )
    plan = None
    if verdict == "매도 강력 권장":
        head = f"[FULL] 전량 매도 권장 ({h.qty:,}주)"
    elif verdict == "안정 보유":
        head = f"[HOLD] 안정 보유 ({h.qty:,}주 유지)"
    elif verdict == "비중 축소":
        try:
            plan = auto_sell.plan_for(h, opp)
        except Exception:
            plan = None
        if plan is not None and (plan.base_qty <= 0 or plan.qty < 0):
            plan = None
        if blocked:
            head = f"[보류] 비중 축소 대기 ({blocked} · 잔량 {h.qty:,}주 유지)"
        elif plan is not None and plan.satisfied:
            head = (
                f"[유지·달성] 추가 매도 없음 "
                f"(기존 {plan.step_from}/{MAX_STEP} 완료 · {h.qty:,}주 보유)"
            )
        elif plan is not None:
            head = (
                f"[매도예정] 추가 {plan.qty:,}주 매도 "
                f"({plan.step_from}/{MAX_STEP}->{plan.step_to}/{MAX_STEP} 목표)"
            )
        else:
            head = f"{_safe_icon(getattr(opp, 'sell_thirds', 0))} 비중 축소"
    else:
        head = f"{_safe_icon(getattr(opp, 'sell_thirds', 0))} {verdict}"
    lines = [_eval_line(opp)]
    if opp.sector_line:
        lines.append(f"* 섹터 동향: {opp.sector_line}")
    if opp.news:
        lines.append(f"* 뉴스: {news_line(opp.news)}")
    lines.append(_return_line(h, opp).replace("- ", "* ", 1))
    if opp.strong:
        lines.append(f"* 판정: {opp.sell_type} ({opp.trigger_text}) -> 3/3 전량 {h.qty:,}주 매도")
    elif verdict == "비중 축소" and plan is not None:
        if blocked:
            lines.append(f"* 이번 회차 조치: 매도 보류 ({blocked}) — 잔량 {h.qty:,}주 유지")
        elif plan.satisfied:
            lines.append(
                f"* 이번 회차 조치: 추가 매도 없음 "
                f"(기존에 매도 완료되어 현재 {h.qty:,}주 그대로 보유)"
            )
            lines.append(
                f"* 누적 진행률: {plan.step_from}/{MAX_STEP} 매도 완료 "
                f"(기준 {plan.base_qty:,}주 중 {plan.sold_qty:,}주 기매도)"
            )
            if plan.target >= MAX_STEP or plan.step_from >= MAX_STEP:
                nxt = "추가 분할 목표 없음"
            else:
                nxt = (
                    f"익절/위험 점수가 올라 목표 비중이 {min(plan.target + 1, MAX_STEP)}/{MAX_STEP} "
                    "이상이 되거나 손절선 도달 시 실행"
                )
            lines.append(f"* 다음 추가 매도 조건: {nxt}")
        else:
            remain = max(0, h.qty - plan.qty)
            lines.append(
                f"* 이번 회차 조치: {plan.qty:,}주 추가 매도 예정 (매도 후 잔량 {remain:,}주 예상)"
            )
            lines.append(
                f"* 누적 진행률: {plan.step_from}/{MAX_STEP} -> {plan.step_to}/{MAX_STEP} 목표 "
                f"(기준 {plan.base_qty:,}주)"
            )
    if blocked and verdict != "비중 축소":
        lines.append(f"* 매매 차단으로 대기 제외: {blocked}")
    if opp.event_exit:
        lines.append(f"* 재료 소멸: {opp.event_exit}")
    lines += _reason_lines(opp)
    supply_ok = _supply_positive(opp)
    thirds = getattr(opp, "event_exit_thirds", 0) or 0
    if opp.event_exit and opp.risk_score == 0 and supply_ok is True and thirds:
        lines.append(
            f"- 참고: 위험 0점 및 수급 양호 상태이나, 재료 소멸 규칙에 따라 "
            f"최소 {thirds}/{MAX_STEP} 목표가 유지됩니다."
        )
    body = "\n".join(_safe_html(line, max_len=300) for line in lines)
    return f"{bold(f'{head} — {label}')}\n{body}\n{fold(_detail_lines(opp))}"


def format_diagnosis(result: DiagnosisResult) -> list[str]:
    """HTML 블록 목록 (send_html_blocks 로 전송). 종목별 상세는 눌러서 펼치는 인용."""
    from utils.account import get_trading_mode_label

    opps = [o for _, o in result.items]
    targets = sum(o.verdict in ("매도 강력 권장", "비중 축소") for o in opps)
    header = "\n".join(
        [
            _DIVIDER,
            bold("[1] Auto Sell 매도 진단 리포트"),
            _DIVIDER,
            esc(f"* 계좌: {get_trading_mode_label()} · {result.run_at:%m/%d %H:%M} · 총 {len(opps)}종목"),
            *(
                [esc(result.budget_gate_report)]
                if getattr(result, "budget_gate_report", "")
                else (
                    [
                        esc(
                            f"* 매도예산: {result.budget_used_pct:.1f}/{result.budget_cap_pct:g}% "
                            f"(예외 {getattr(result, 'budget_exempt_n', 0)}건 · "
                            f"분할 {len(getattr(result, 'budget_slices', []) or [])}건 · "
                            f"defer {len(result.budget_deferred)}건)"
                        )
                    ]
                    if getattr(result, "budget_cap_pct", 0) > 0
                    else []
                )
            ),
            esc(
                f"* 기준: [FULL] 3/3 전량({TRIGGER}점↑/절대손절) · [2/3] 누적 "
                f"({WATCH_HIGH}~{TRIGGER - 1}점) · [1/3] 누적 ({WATCH}~{WATCH_HIGH - 1}점) · "
                f"[HOLD] 안정({WATCH}점↓)"
            ),
            esc(
                "* 손실 구간(수익률 -3%↓ + 위험 50점↑)은 누적 2/3 · "
                "시간 손절(5영업일↑ · +1% 미만 · MA20 아래)은 비중 축소"
            ),
            esc(
                f"* {MAX_STEP}분할 매도: 점수 등급 = 1차 매도 직전 보유(기준)의 누적 매도 목표 · "
                "이미 판 만큼은 빼고 남은 차이만 매도 · 체결 확인 후 기록 (auto frac)"
            ),
            *([esc("* AI 뉴스·공시: 악재(음수) 점수의 절댓값을 위험 트랙에 가산")] if result.news else []),
            esc("* 종목별 인용 박스를 누르면 상세 근거가 펼쳐집니다."),
        ]
    )
    blocked_n = 0
    satisfied_n = 0
    exec_n = 0
    for h, opp in result.items:
        blocked = result.blocked.get(h.code, "")
        if blocked:
            blocked_n += 1
            continue
        if h.code in result.satisfied or opp.verdict == "안정 보유":
            satisfied_n += 1
            continue
        if opp.verdict in ("매도 강력 권장", "비중 축소"):
            exec_n += 1
    header = header + "\n" + _safe_html(
        f"> 진단 요약: 매도 예정 {exec_n}종목 / 보류 {blocked_n}종목 / 기달성·유지 {satisfied_n}종목"
    )
    order = {"매도 강력 권장": 0, "비중 축소": 1, "안정 보유": 2, "데이터 오류": 3, "진단 실패": 4}

    def _group(item: tuple) -> tuple:
        h, opp = item
        if result.blocked.get(h.code):
            group = 1
        elif h.code in result.satisfied or opp.verdict == "안정 보유":
            group = 2
        elif opp.verdict in ("매도 강력 권장", "비중 축소"):
            group = 0
        else:
            group = 3
        return (group, order.get(opp.verdict, 9), -opp.top_score)

    blocks = [market_panel_html(result.markets, "sell"), header]
    last_group = None
    group_title = {0: "[매도 예정]", 1: "[보류]", 2: "[기달성·유지]", 3: "[기타]"}
    for h, opp in sorted(result.items, key=_group):
        group = _group((h, opp))[0]
        if group != last_group:
            blocks.append(_safe_html(group_title.get(group, "[기타]")))
            last_group = group
        blocks.append(_stock_block(h, opp, result.blocked.get(h.code, "")))

    lines = [_DIVIDER, "[승인 대기]"]
    rebal = result.rebalance
    if rebal is not None and rebal.needed:
        count = sum(1 for p in result.pending if p.kind == auto_sell.KIND_REBALANCE)
        lines.append(f"{rebal.headline} → 주식 비중 {rebal.limit.limit_pct:g}% 축소 리밸런싱 매도 {count}건 ([REBAL])")
    if not result.pending:
        if targets and result.satisfied and not result.blocked:
            lines.append("> 매도 대상 종목이 모두 목표 비중까지 이미 매도돼 추가 매도 없이 대기 큐를 종료합니다.")
        elif targets:
            lines.append("> 매도 대상 종목이 모두 매매 차단 상태이거나 목표 비중까지 이미 매도돼 대기 큐를 종료합니다.")
        else:
            lines.append("> 매도 강력 권장·비중 축소 종목이 없습니다. 대기 큐를 종료합니다.")
    elif result.closed:
        if result.deferred_id:
            lines += [
                f"> 매도 대상 {len(result.pending)}건 · {result.closed}",
                (
                    f"* 장외 진단 유예 저장 (defer id={result.deferred_id}) — "
                    "장 개시 재검증(갭하락 긴급상향·상방반등 무효화·open_guard 대기) → y/n 승인"
                ),
            ]
        else:
            lines += [
                f"> 매도 대상 {len(result.pending)}건이 있지만 {result.closed}",
                "* 승인 대기를 만들지 않았습니다. 장 시간에 auto sell 로 다시 진단해 주세요.",
            ]
    else:
        from utils.settings import require_trade_confirm

        minutes = result.timeout_sec // 60
        auto_exec = not require_trade_confirm()
        lines[1] = "[자동 매도 집행]" if auto_exec else "[승인 대기]"
        lines.append(
            f"> 아래 {len(result.pending)}건을 시장가로 {'자동 매도합니다 (y 생략).' if auto_exec else '매도하시겠습니까?'}"
        )
        for idx, p in enumerate(result.pending, 1):
            qty_note = ""
            if p.orig_qty and p.orig_qty != p.qty:
                qty_note = f" · 조정 {p.orig_qty}→{p.qty}주"
            elif p.y_excluded:
                qty_note = " · y제외(번호만)"
            gem = f" · {p.gemini_note}" if p.gemini_note else ""
            rank = f" · 순위: {p.rank_note}" if getattr(p, "rank_note", "") else ""
            urg = f" · U{getattr(p, 'urgency_tier', 4)}"
            lines.append(
                f"{idx}. {p.icon} {p.label} {p.mode} {p.qty:,}주 (보유 {p.held_qty:,}주) — {p.sell_type}{qty_note}{gem}{rank}{urg}"
            )
            if result.review is not None:
                lines += result.review.lines_for(p.code)
        if result.gemini_excluded:
            lines.append(f"* AI REJECT 제외 {len(result.gemini_excluded)}건: "
                         + ", ".join(f"{p.label}" for p in result.gemini_excluded[:8]))
        if result.review is not None:
            lines.append(result.review.footer())
        if auto_exec:
            lines.append("* 모의투자 또는 auto trade auto — 진단 직후 주문을 전송합니다.")
        else:
            lines += [
                selection_hint(len(result.pending), "매도"),
                f"* {minutes}분 안에 입력하지 않거나 다른 명령을 입력하면 자동 취소됩니다.",
            ]
    blocks.append(esc(_mask_sensitive("\n".join(lines))))
    return blocks


# ---------------------------------------------------------------------------
# 2단계 리포트
# ---------------------------------------------------------------------------


def _execution_block(ex: SellExecution) -> list[str]:
    o = ex.order
    if not ex.ok:
        keep = " · 손절 감시 유지" if ex.stop_registered else ""
        return [f"[ERR] {o.label}", f"* {ex.error}{keep}"]
    lines = [f"[OK] {o.icon} {o.label} — {o.mode} 매도"]
    left = f" · 잔여 {ex.remaining:,}주" if ex.remaining else ""
    if ex.fill_qty >= ex.qty:
        lines.append(f"* 주문: 시장가 매도 완료 (수량: {ex.qty:,}주{left} · 주문번호 {ex.ord_no})")
    else:
        lines.append(
            f"* 주문: 시장가 매도 접수 (수량: {ex.qty:,}주 · 체결 {ex.fill_qty:,}주{left} · 주문번호 {ex.ord_no})"
        )
    if ex.fill_qty:
        if o.avg_price:
            from utils.trade_costs import net_return_pct

            gross = (ex.fill_price / o.avg_price - 1) * 100
            net = net_return_pct(o.avg_price, ex.fill_price)
            ret = f" (명목 {gross:+.1f}% · 세후 {net:+.1f}%)"
        else:
            ret = ""
        lines.append(f"* 최종 체결가: {ex.fill_price:,.0f}원{ret}")
    else:
        lines.append("* 최종 체결가: 체결 확인 전 (잠시 후 report 로 확인)")
    if ex.stop_kept_qty:
        stop = f"잔여 {ex.stop_kept_qty:,}주 손절 감시 유지 · 대기 상태 해제 완료"
    elif ex.stop_registered:
        stop = "손절 감시 큐 및 대기 상태 정상 해제 완료"
    else:
        stop = "대기 상태 해제 완료 (손절 감시 미등록 종목)"
    lines.append(f"* 감시: {stop}")
    if ex.remaining:
        lines.append(
            f"* 분할 매도: 체결 확인 후 누적 {o.step_to}/{MAX_STEP} 매도 완료로 기록 · "
            f"잔량 {ex.remaining:,}주 (auto frac 으로 확인)"
        )
    else:
        lines.append("* 분할 매도: 전량 체결 확인 후 분할 매매 상태 초기화")
    return lines


def format_execution(execs: list[SellExecution]) -> str:
    ok = sum(ex.ok for ex in execs)
    title = "Auto Sell 매도 집행 완료" if ok else "Auto Sell 매도 실패"
    lines = [
        _DIVIDER,
        f"[1] {title}",
        _DIVIDER,
        f"* 주문 접수: {ok} / {len(execs)}종목",
    ]
    for ex in execs:
        lines += ["", *_execution_block(ex)]
    if ok:
        from utils.trade_costs import format_trade_costs_report, get_trade_costs

        samples = []
        for ex in execs:
            if ex.ok and ex.fill_qty and ex.order.avg_price:
                samples.append((ex.order.avg_price, ex.fill_price, ex.fill_qty or 1))
        if samples:
            lines += ["", format_trade_costs_report(samples=samples)]
        else:
            c = get_trade_costs()
            lines += [
                "",
                "> 수익률: 명목(체결가/평단)과 세후(수수료·거래세 차감)를 병기합니다 "
                f"(매수 {c['buy_fee_pct']:.3f}% / 매도 {c['sell_fee_pct']:.3f}% / 거래세 {c['sell_tax_pct']:.3f}%)",
            ]
    return "\n".join(lines)
