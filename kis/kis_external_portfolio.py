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
    manager,
)
from trading.position_action import (
    AccountAnalysis,
    ActionRules,
    PositionAnalysis,
    build_missed_stop_guide,
    chart_context_from_item,
    determine_position_action,
    leader_avg_from_item,
)
from trading.signal_log import record_position_actions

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
        time.sleep(_KIS_QUOTE_GAP)
    positions.sort(key=lambda p: (p.ok, p.value if p.ok else 0.0), reverse=True)
    return ExternalPortfolio(account, manager.info(account).get("broker", ""), positions)


def analyze_external_account_kis(
    pf: ExternalPortfolio,
    *,
    progress: Callable[[str], None] | None = None,
    rules: ActionRules | None = None,
) -> AccountAnalysis:
    """한투 일봉·수급 기반 종합점수 → position_action (키움 watch real anal 과 동일 규칙)."""
    rules = rules or ActionRules.from_settings()
    out = AccountAnalysis(pf, rules)
    total = len(pf.evaluated)
    for idx, p in enumerate(pf.evaluated, 1):
        h = p.holding
        if progress:
            progress(f"{idx}/{total} {h.name or h.code}")
        scored = score_stock_kis(h.code, h.name or "")
        if isinstance(scored, str):
            item: KisTotalItem | None = None
            note = scored
            total_score = None
        else:
            item = scored
            note = ""
            total_score = item.total
        action = determine_position_action(p.return_pct, total_score, rules)
        guide = None
        if p.return_pct <= rules.hard_stop_pct:
            guide = build_missed_stop_guide(
                return_pct=p.return_pct,
                price=float(p.price),
                avg_price=float(p.holding.avg_price),
                weight_pct=pf.weight_pct(p),
                total_score=total_score,
                rules=rules,
                chart=chart_context_from_item(item),
                leader_avg_price=leader_avg_from_item(item),
                action_kind=action.kind,
            )
        out.rows.append(
            PositionAnalysis(
                p,
                pf.weight_pct(p),
                action,
                item,
                "" if item else note,
                guide,
            )
        )
        time.sleep(0.15)
    record_position_actions(out)
    return out