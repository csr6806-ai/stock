"""타사 계좌 평가·분석 — 한투 OpenAPI 시세 + KIS 종합점수."""

from __future__ import annotations

import time
from collections.abc import Callable

from kis.kis_quote import inquire_price
from kis.kis_session import KisSessionError
from kis.kis_total import KisTotalItem, score_stock_kis
from trading.external_account import (
    ExternalAccountError,
    ExternalPortfolio,
    Holding,
    PositionEval,
    holding_days,
    manager,
)
from trading.external_watch_state import get_account_state
from trading.position_action import (
    STAGNANT_EXIT,
    AccountAnalysis,
    ActionRules,
    PositionAnalysis,
    apply_stagnant_overlay,
    build_missed_stop_guide,
    chart_context_from_item,
    determine_position_action,
    effective_hard_stop_pct,
    is_bear_market,
    leader_avg_from_item,
    stagnant_base_eligible,
)
from trading.signal_log import record_position_actions
from trading.watch_real_rules import (
    apply_concentration_overlay,
    apply_regime_overlay,
    apply_winner_protect,
    enrich_protect_note,
)

_KIS_QUOTE_GAP = 1.1


def _parse_price(payload: dict) -> tuple[int, float | None]:
    out = payload.get("output") or {}
    pr = int(str(out.get("stck_prpr") or "0").replace(",", "") or 0)
    rate_raw = out.get("prdy_ctrt")
    change: float | None = None
    if rate_raw is not None and str(rate_raw).strip():
        try:
            change = float(str(rate_raw).replace(",", ""))
        except ValueError:
            change = None
    return pr, change


def calculate_external_portfolio_kis(account_name: str) -> ExternalPortfolio:
    """external_accounts.json 잔고 → 한투 inquire_price 로 평가."""
    account = manager.find(account_name)
    if account is None:
        names = ", ".join(manager.account_names()) or "없음"
        raise ExternalAccountError(f"등록되지 않은 계좌입니다: {account_name} (등록된 계좌: {names})")
    holdings = manager.holdings(account)
    if not holdings:
        raise ExternalAccountError(f"[{account}] 계좌에 등록된 보유 종목이 없습니다.")
    positions: list[PositionEval] = []
    for h in holdings:
        try:
            payload = inquire_price(h.code)
            price, change = _parse_price(payload)
            if price < 1:
                positions.append(PositionEval(h, 0, None, "시세 없음"))
            else:
                positions.append(PositionEval(h, price, change, ""))
        except KisSessionError as exc:
            positions.append(PositionEval(h, 0, None, str(exc)[:80]))
        except Exception as exc:  # noqa: BLE001 — 종목 단위 실패는 리포트에 남기고 계속
            positions.append(PositionEval(h, 0, None, f"시세 오류: {exc}"[:80]))
        time.sleep(_KIS_QUOTE_GAP)
    positions.sort(key=lambda p: (p.ok, p.value if p.ok else 0.0), reverse=True)
    return ExternalPortfolio(account, manager.info(account).get("broker", ""), positions)


def analyze_external_account_kis(
    pf: ExternalPortfolio,
    *,
    progress: Callable[[str], None] | None = None,
    rules: ActionRules | None = None,
) -> AccountAnalysis:
    """한투 일봉·수급 기반 종합점수 → position_action (키움 watch real anal 과 동일 규칙).

    종목별 채점 예외는 해당 종목만 실패 처리하고 계좌 전체 분석을 중단하지 않는다.
    """
    rules = rules or ActionRules.from_settings()
    out = AccountAnalysis(pf, rules)
    total = len(pf.evaluated)
    state = get_account_state(getattr(pf, "account", "") or "")
    bear_seen = False
    deferred = 0
    for idx, p in enumerate(pf.evaluated, 1):
        h = p.holding
        if progress:
            progress(f"{idx}/{total} {h.name or h.code}")
        item: KisTotalItem | None = None
        note = ""
        total_score: int | None = None
        try:
            scored = score_stock_kis(h.code, h.name or "")
            if isinstance(scored, str):
                note = scored
            else:
                item = scored
                total_score = item.total
        except Exception as exc:  # noqa: BLE001 — 한 종목 실패로 전체 계좌분석 중단 방지
            note = f"채점 예외: {exc}"[:80]
            print(f"[kis-watch-real-anal] {h.code} 채점 실패: {exc}", flush=True)

        action = determine_position_action(p.return_pct, total_score, rules)
        code = h.code
        st = state.get(code) or {}
        peak = st.get("peak_pnl_pct")
        try:
            peak_f = float(peak) if peak is not None else None
        except (TypeError, ValueError):
            peak_f = None
        try:
            partial_stage = int(st.get("partial_stage") or 0)
        except (TypeError, ValueError):
            partial_stage = 0
        atr = 0.0
        if item is not None:
            m = getattr(item.chart, "metrics", None) or {}
            try:
                atr = float(m.get("atr_pct") or 0)
            except (TypeError, ValueError):
                atr = 0.0
        atr_arg = atr if atr > 0 else None
        action = apply_winner_protect(
            action,
            p.return_pct,
            peak_pnl_pct=peak_f,
            partial_stage=partial_stage,
            atr_pct=atr,
            rules=rules,
        )
        action = enrich_protect_note(action, avg_price=float(h.avg_price), atr_pct=atr)
        days = holding_days(h)
        stagnant_kw = dict(
            total_score=total_score,
            partial_stage=partial_stage,
            mfe_pct=peak_f,
        )
        if stagnant_base_eligible(action, p.return_pct, days, rules, mfe_pct=peak_f):
            after = apply_stagnant_overlay(
                action,
                p.return_pct,
                days,
                rules,
                **stagnant_kw,
            )
            if after.kind != STAGNANT_EXIT and (
                (total_score is not None and total_score >= rules.stagnant_protect_min_score)
                or (rules.stagnant_require_non_partial and partial_stage >= 1)
            ):
                deferred += 1
            action = after
        else:
            action = apply_stagnant_overlay(
                action,
                p.return_pct,
                days,
                rules,
                **stagnant_kw,
            )
        weight = pf.weight_pct(p)
        action = apply_concentration_overlay(action, weight, rules=rules)
        market_state = ""
        market_panic = False
        if item is not None:
            market_panic = bool(getattr(item.chart, "market_panic", False))
            market_state = str(getattr(item.chart, "regime_label", "") or "")
        if is_bear_market(market_state):
            bear_seen = True
        action = apply_regime_overlay(
            action,
            p.return_pct,
            market_state=market_state,
            market_panic=market_panic,
            rules=rules,
        )
        guide = None
        hard = effective_hard_stop_pct(rules, market_state, atr_arg)
        if p.return_pct <= hard:
            guide = build_missed_stop_guide(
                return_pct=p.return_pct,
                price=float(p.price),
                avg_price=float(h.avg_price),
                weight_pct=weight,
                total_score=total_score,
                rules=rules,
                chart=chart_context_from_item(item),
                leader_avg_price=leader_avg_from_item(item),
                action_kind=action.kind,
                hard_stop_pct=hard,
            )
        out.rows.append(
            PositionAnalysis(
                p,
                weight,
                action,
                item,
                "" if item else note,
                guide,
            )
        )
        time.sleep(0.15)
    out.stagnant_deferred = deferred
    if bear_seen:
        out.market_state_label = "Bear"
        out.effective_hard_pct = effective_hard_stop_pct(rules, "Bear")
    else:
        out.market_state_label = "Neutral/Bull"
        out.effective_hard_pct = float(rules.hard_stop_pct)
    record_position_actions(out)
    return out
