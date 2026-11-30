"""한투 온디맨드 종목·보유 분석 (REST FlowData + 선택적 WS 현재가)."""

from __future__ import annotations

from kis.kis_account import inquire_balance_all
from kis.kis_adapter import to_standard_flow_data
from kis.kis_session import KisSessionError, get_mode
from kis.kis_websocket import RealtimeTick, fetch_realtime_tick
from trading.report_format import SEP, section_title
from trading.smart_score import calculate_smart_score, supply_area_brief
from utils.settings import get_kis

_MODE_LABEL = {"paper": "모의투자", "real": "실전투자"}


def _factor_plain(score) -> str:
    pos = score.positives[0].text if score.positives else ""
    neg = score.negatives[0].text if score.negatives else ""
    if pos and neg:
        return f"+ {pos[:80]} / − {neg[:80]}"
    return pos or neg or "(특이 요인 없음)"


def _block(flow, score, tick: RealtimeTick | None, *, rank: int | None = None) -> list[str]:
    prefix = f"{rank}. " if rank is not None else ""
    lines = [
        f"{prefix}{flow.label} — {score.total}점 · {score.conclusion}",
        f"  {supply_area_brief(score)}",
        f"  {_factor_plain(score)}",
    ]
    if tick:
        lines.append(
            f"  [WS] {tick.price:,}원 ({tick.change:+,} · {tick.change_rate:+.2f}%)"
            f" · 누적 {tick.volume:,} · 체결강도 {tick.strength:.1f} @ {tick.time}"
        )
    elif flow.errors:
        lines.append(f"  REST 제한/미조회: {', '.join(f'{k}={v}' for k, v in flow.errors.items())}")
    return lines


def analyze_symbol(stk_cd: str, *, use_ws: bool = True) -> str:
    flow = to_standard_flow_data(stk_cd)
    score = calculate_smart_score(flow)
    tick: RealtimeTick | None = None
    ws_err = ""
    if use_ws:
        try:
            tick = fetch_realtime_tick(flow.stk_cd)
        except KisSessionError as exc:
            ws_err = str(exc)[:120]
    lines = [
        *section_title(1, f"한투 종목 분석 · {flow.label}"),
        f"* 모드: {_MODE_LABEL.get(get_mode() or 'paper', get_mode())} · 데이터 source: 한투 Open API",
        *_block(flow, score, tick),
    ]
    if ws_err and not tick:
        lines.append(f"* 실시간(WS): 미수신 — {ws_err}")
    lines += [
        SEP,
        "> 프로그램·공매도 TR은 키움 전용 — 해당 영역은 중립 처리될 수 있습니다.",
        "> 상세: kis flow {코드}",
    ]
    return "\n".join(lines)


def analyze_holdings() -> str:
    raw = inquire_balance_all()
    cfg = get_kis()
    max_n = int(cfg.get("anal_max_holdings", 10))
    from kis.kis_adapter import to_standard_portfolio

    pf = to_standard_portfolio(raw)
    holdings = sorted(pf.positions.values(), key=lambda p: p.evaluation, reverse=True)
    if not holdings:
        return "보유 종목이 없습니다. kis r 로 잔고를 확인하세요."
    targets = holdings[:max_n]
    lines = [
        *section_title(1, f"한투 보유 종목 분석 ({len(targets)}종목)"),
        f"* 상위 {len(targets)}종목 (설정 kis.anal_max_holdings={max_n}) · REST only",
        SEP,
    ]
    for idx, pos in enumerate(targets, 1):
        flow = to_standard_flow_data(pos.code, stk_nm=pos.name)
        score = calculate_smart_score(flow)
        lines += _block(flow, score, None, rank=idx)
        lines.append(
            f"    보유 {pos.qty:,}주 @ {pos.avg_price:,} → {pos.price:,}원"
            + (f" (평가 {pos.evaluation:,}원)" if pos.evaluation else "")
        )
        lines.append("")
    if len(holdings) > max_n:
        lines.append(f"> 나머지 {len(holdings) - max_n}종목은 kis anal {{코드}} 로 개별 조회하세요.")
    return "\n".join(lines).rstrip()