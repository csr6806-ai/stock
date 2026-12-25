"""kis auto buy — 조건(실전) 또는 watchlist + 종합점수 + entry_guard/portfolio_risk + 현금 주문."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime

from kis.kis_account import inquire_balance_all, _int
from kis.kis_adapter import build_guard_snapshot, load_kis_portfolio
from kis.kis_buy_guards import (
    evaluate_kis_buy_gates,
    kis_auto_buy_settings,
    note_entry_success,
    try_markets,
)
from kis.kis_condition import condition_stocks
from kis.kis_order import inquire_psbl_buy_qty, order_cash_buy
from kis.kis_quote import inquire_price
from kis.kis_session import KisSessionError, get_mode
from kis.kis_total import KisTotalItem, score_stock_kis
from trading.report_format import SEP
from utils.settings import get_auto_buy_settings, get_kis


@dataclass
class KisBuyRow:
    code: str
    name: str
    score: int
    qty: int = 0
    price: int = 0
    ord_no: str = ""
    skip: str = ""
    error: str = ""
    guard_status: str = ""
    guard_detail: str = ""
    scale: float = 1.0
    rr: float | None = None
    drift_pct: float | None = None
    cap_reason: str = ""
    ref_price: int = 0
    live_price: int = 0
    regime: str = ""
    soften_reasons: list = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code


@dataclass
class KisAutoBuyResult:
    budget: int
    deposit: int
    cond_seq: str
    rows: list[KisBuyRow] = field(default_factory=list)


def _deposit() -> int:
    raw = inquire_balance_all()
    out2 = raw.get("output2")
    if isinstance(out2, list):
        out2 = out2[0] if out2 else {}
    if not isinstance(out2, dict):
        out2 = {}
    return _int(out2.get("nxdy_excc_amt") or out2.get("dnca_tot_amt"))


def _stop_pct_for_sizing(gate, snap, fallback: float) -> float:
    for obj in (gate, snap, getattr(gate, "guard", None) if gate is not None else None):
        if obj is None:
            continue
        for attr in ("stop_pct", "stop_width_pct"):
            val = getattr(obj, attr, None)
            if val is None:
                continue
            try:
                num = abs(float(val))
            except (TypeError, ValueError):
                continue
            if num > 0:
                return num
    return fallback


def _regime_label(markets: dict | None) -> str:
    if not isinstance(markets, dict):
        return ""
    for key in ("regime", "regime_label", "market_regime", "label", "status"):
        val = markets.get(key)
        if val:
            return str(val)
    return ""


def _audit_kis_skip(row: KisBuyRow, *, reason: str) -> None:
    """공통 buy_skip_audit.jsonl 기록. 쓰기 실패는 주문을 막지 않는다."""
    try:
        _write_kis_skip_audit(row, reason=reason)
    except Exception as exc:
        print(f"[WARN] kis buy skip audit write failed: {exc}", flush=True)


def _write_kis_skip_audit(row: KisBuyRow, *, reason: str) -> None:
    try:
        kis_cfg = get_kis()
        if not kis_cfg.get("kis_skip_audit_enabled", True):
            return
        from trading.auto_buy import _SKIP_AUDIT

        ref = int(row.ref_price or row.price or 0)
        live = int(row.live_price or row.price or 0)
        payload = {
            "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "code": str(row.code or ""),
            "name": str(row.name or ""),
            "score": float(row.score or 0.0),
            "price": float(live or ref),
            "ref_price": float(ref),
            "live_price": float(live),
            "reason": str(reason or row.skip or ""),
            "reason_code": str(row.cap_reason or ""),
            "cap_reason": str(row.cap_reason or ""),
            "drift_pct": row.drift_pct,
            "source": "kis_auto_buy",
            "soften_reasons": list(row.soften_reasons or []),
            "combined_scale": float(row.scale or 0.0),
            "regime": str(row.regime or ""),
        }
        target = _SKIP_AUDIT
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception as exc:
        print(f"[WARN] kis buy skip audit write failed: {exc}", flush=True)


def run_auto_buy(
    budget: int,
    cond_seq: str,
    *,
    codes: list[str] | None = None,
) -> KisAutoBuyResult:
    if budget < 10_000:
        raise KisSessionError("예산은 10,000원 이상")
    cfg = get_auto_buy_settings()
    min_score = int(cfg.get("min_score", 60))
    max_stocks = int(cfg.get("max_stocks", 3))
    deposit = _deposit()
    if deposit < budget:
        raise KisSessionError(f"D+2 예수금 {deposit:,}원 < 예산 {budget:,}원")
    if codes is None:
        if (get_mode() or "paper") != "real":
            raise KisSessionError(
                "조건식 auto buy 는 kis login real 필요. 모의는 kis watch buy {금액}"
            )
        from api.condition_catalog import parse_cond_seq_list

        seqs = parse_cond_seq_list(cond_seq)
        cond_seq = ",".join(seqs)
        if len(seqs) == 1:
            codes = condition_stocks(seqs[0])
        else:
            from kis.kis_condition import condition_stocks_multi

            codes = condition_stocks_multi(seqs)
    if not codes:
        raise KisSessionError("매수 대상 종목 없음")
    items: list[KisTotalItem] = []
    try:
        pace = float(kis_auto_buy_settings().get("score_pacing_sec", 0.08))
    except (TypeError, ValueError):
        pace = 0.08
    pace = max(0.0, pace)
    for code in codes[: int(get_kis().get("recmtotal_max", 20))]:
        try:
            scored = score_stock_kis(code)
        except Exception as exc:
            print(f"[kis_auto_buy] 채점 실패 {code}: {type(exc).__name__}: {exc}", flush=True)
            continue
        if pace:
            time.sleep(pace)
        if isinstance(scored, KisTotalItem) and scored.total >= min_score:
            items.append(scored)
    items.sort(key=lambda x: x.total, reverse=True)
    targets = items[:max_stocks]
    if not targets:
        raise KisSessionError(f"{min_score}점 이상 종목 없음")

    left = min(budget, deposit)
    per = max(10_000, budget // max(len(targets), 1))
    rows: list[KisBuyRow] = []
    pending: list[tuple[str, int]] = []
    portfolio = None
    markets = {}
    kis_cfg = get_kis()
    if kis_cfg.get("enforce_portfolio_risk", True) or kis_cfg.get("enforce_entry_guard", True):
        try:
            portfolio = load_kis_portfolio()
        except Exception as exc:
            print(f"[kis_auto_buy] 잔고 스냅샷 실패: {exc}", flush=True)
            portfolio = None
        markets = try_markets()

    for item in targets:
        if left < 10_000:
            break
        code = item.data.stk_cd
        row = KisBuyRow(code=code, name=item.data.label, score=item.total)
        try:
            price_out = inquire_price(code)
            pr = _int((price_out.get("output") or {}).get("stck_prpr"))
            initial_pr = pr
            row.price = pr
            row.ref_price = initial_pr
            row.live_price = pr
            row.regime = _regime_label(markets)
            if pr < 1:
                row.skip = "현재가 없음"
                row.guard_status = "block"
                row.guard_detail = "현재가 없음"
                rows.append(row)
                continue
            alloc = min(left, per)
            from utils.trade_costs import max_affordable_qty

            snap = None
            try:
                snap = build_guard_snapshot(code, name=row.name)
            except Exception as exc:
                print(f"[kis_auto_buy] 스냅샷 실패 {code}: {exc}", flush=True)
                snap = None
            snap_price = int(getattr(snap, "price", 0) or 0) if snap is not None else 0
            if initial_pr > 0 and snap_price > 0:
                row.drift_pct = (snap_price - initial_pr) / initial_pr * 100.0
                try:
                    drift_lim = float(kis_cfg.get("kis_max_order_drift_pct", 1.5))
                except (TypeError, ValueError):
                    drift_lim = 1.5
                try:
                    down_lim = abs(float(kis_auto_buy_settings().get("max_down_drift_pct", 2.0)))
                except (TypeError, ValueError):
                    down_lim = 2.0
                row.live_price = snap_price
                if row.drift_pct >= drift_lim:
                    row.skip = f"상방 추격 드리프트 (+{row.drift_pct:.2f}%)"
                    row.cap_reason = "DRIFT_UP"
                    row.qty = 0
                    _audit_kis_skip(row, reason=row.skip)
                    rows.append(row)
                    continue
                if row.drift_pct <= -down_lim:
                    row.skip = f"하방 급락 드리프트 ({row.drift_pct:.2f}%)"
                    row.cap_reason = "DRIFT_DOWN"
                    row.qty = 0
                    _audit_kis_skip(row, reason=row.skip)
                    rows.append(row)
                    continue
            else:
                row.drift_pct = None

            if kis_cfg.get("enforce_entry_guard", True) and snap is not None and snap_price > 0:
                row.price = snap_price
                row.live_price = snap_price
                pr = snap_price

            if kis_cfg.get("kis_risk_sizing_enabled", True):
                try:
                    buy_cfg = get_auto_buy_settings()
                    fallback = float(buy_cfg.get("risk_sizing_stop_max_pct", 6.0) or 6.0)
                except (TypeError, ValueError):
                    fallback = 6.0
                stop_pct = _stop_pct_for_sizing(None, snap, fallback)
                try:
                    from trading.exit_policy import calc_risk_capped_alloc

                    capped, _note = calc_risk_capped_alloc(
                        alloc,
                        budget,
                        stop_pct,
                        cfg={"risk_sizing_enabled": True},
                    )
                    if int(capped) < int(alloc):
                        alloc = int(capped)
                        row.cap_reason = "1R_CAP"
                except Exception as exc:
                    print(f"[WARN] kis 1R sizing skipped: {exc}", flush=True)

            psbl = inquire_psbl_buy_qty(code)
            qty = max_affordable_qty(alloc, pr)
            if psbl is not None:
                try:
                    psbl_n = int(psbl)
                except (TypeError, ValueError):
                    psbl_n = 0
                if psbl_n <= 0:
                    row.skip = "주문가능수량 0"
                    row.cap_reason = "PSBL_ZERO"
                    row.qty = 0
                    _audit_kis_skip(row, reason=row.skip)
                    rows.append(row)
                    continue
                qty = min(psbl_n, qty)
            else:
                psbl_n = None
            try:
                min_order = max(10_000, int(kis_cfg.get("kis_min_order_amount_krw", 100_000)))
            except (TypeError, ValueError):
                min_order = 100_000
            if qty < 1:
                row.skip = f"1주 미만 (배정 {alloc:,}원)"
                if alloc < min_order or (qty * pr) < min_order:
                    row.cap_reason = "MIN_ORDER"
                    _audit_kis_skip(row, reason=row.skip)
                rows.append(row)
                continue

            gate = evaluate_kis_buy_gates(
                code,
                row.name,
                price=pr,
                qty=qty,
                alloc=alloc,
                portfolio=portfolio,
                pending=pending,
                markets=markets,
                snap=snap if kis_cfg.get("enforce_entry_guard", True) else None,
                max_qty_cap=psbl_n,
                qty_fn=max_affordable_qty,
            )
            if kis_cfg.get("kis_risk_sizing_enabled", True):
                try:
                    buy_cfg = get_auto_buy_settings()
                    fallback = float(buy_cfg.get("risk_sizing_stop_max_pct", 6.0) or 6.0)
                except (TypeError, ValueError):
                    fallback = 6.0
                stop_after = _stop_pct_for_sizing(gate, snap, fallback)
                stop_before = _stop_pct_for_sizing(None, snap, fallback)
                if stop_after > stop_before and not gate.blocked:
                    try:
                        from trading.exit_policy import calc_risk_capped_alloc

                        capped, _note = calc_risk_capped_alloc(
                            gate.alloc,
                            budget,
                            stop_after,
                            cfg={"risk_sizing_enabled": True},
                        )
                        if int(capped) < int(gate.alloc):
                            gate.alloc = int(capped)
                            gate.qty = max_affordable_qty(gate.alloc, pr)
                            if psbl_n is not None:
                                gate.qty = min(gate.qty, psbl_n)
                            if not row.cap_reason:
                                row.cap_reason = "1R_CAP"
                    except Exception as exc:
                        print(f"[WARN] kis 1R gate sizing skipped: {exc}", flush=True)
            row.scale = gate.scale
            row.guard_status = gate.guard_status
            row.guard_detail = gate.guard_detail
            row.rr = gate.rr
            if gate.guard is not None:
                row.soften_reasons = [
                    str(getattr(c, "label", "") or "")
                    for c in (getattr(gate.guard, "soft_passes", None) or [])
                    if getattr(c, "label", "")
                ]
            if gate.blocked:
                row.skip = f"가드 차단 — {gate.guard_detail}"
                if not row.cap_reason:
                    row.cap_reason = "GUARD_BLOCK"
                row.qty = 0
                _audit_kis_skip(row, reason=row.skip)
                rows.append(row)
                continue
            qty = gate.qty
            alloc = gate.alloc
            notional = int(qty) * int(pr)
            if qty < 1 or notional < min_order or alloc < min_order:
                row.skip = gate.guard_detail or f"최소주문금액 미달 (배정 {alloc:,}원)"
                if qty < 1 and not gate.guard_detail:
                    row.skip = f"1주 미만 (배정 {alloc:,}원)"
                if not row.cap_reason:
                    row.cap_reason = "MIN_ORDER"
                row.qty = 0
                _audit_kis_skip(row, reason=row.skip)
                rows.append(row)
                continue

            res = order_cash_buy(code, qty)
            row.qty = qty
            row.ord_no = res.order_no
            spent = qty * pr
            left -= spent
            pending.append((code, spent))
            held = (
                portfolio is not None
                and portfolio.position(code) is not None
                and int(getattr(portfolio.position(code), "qty", 0) or 0) > 0
            )
            note_entry_success(code, new_entry=not held)
        except KisSessionError as exc:
            row.error = str(exc)[:100]
        except Exception as exc:
            row.error = f"{type(exc).__name__}: {str(exc)[:80]}"
            print(f"[kis_auto_buy] 종목 처리 실패 {code}: {row.error}", flush=True)
        rows.append(row)
        time.sleep(1.1)
    return KisAutoBuyResult(budget, deposit, cond_seq, rows)


def format_auto_buy_report(result: KisAutoBuyResult) -> str:
    """한투 자동매수 + 공통 가드 결과 (이모지 없음)."""
    rows = result.rows
    blocked = [r for r in rows if r.guard_status == "block" or (r.skip and "가드" in r.skip)]
    ordered = [r for r in rows if r.ord_no]
    skipped = [r for r in rows if r.skip]
    errors = [r for r in rows if r.error]
    # 후보 = 채점 후 주문 시도 대상 전체
    n = len(rows)
    k = len([r for r in rows if r.ord_no or (r.guard_status in ("pass", "soft") and not r.skip)])
    m = len(blocked)
    lines = [
        SEP,
        "[1] 한투(KIS) 자동매수 및 공통 가드 결과",
        f"* 대상 후보: 총 {n}종목 (통과 {k}종목 / 차단 {m}종목)",
        f"* 예산 {result.budget:,}원 · 예수금 {result.deposit:,}원 · 조건 {result.cond_seq}",
        f"* 체결: {len(ordered)}건 / 건너뜀: {len(skipped)}건 / 오류: {len(errors)}건",
    ]
    if ordered:
        for r in ordered:
            rr = f" / 손익비 {r.rr:.2f}" if r.rr is not None else ""
            scale_note = f"비중 {r.scale:.1f}배"
            extra = ""
            if r.drift_pct is not None:
                extra += f", 드리프트 {r.drift_pct:+.2f}%"
            if r.cap_reason:
                extra += f", 제약 {r.cap_reason}"
            lines.append(f"* 주문 체결: {r.label} {r.qty:,}주 ({scale_note}{rr}{extra})")
            if r.guard_detail and r.scale < 1.0:
                lines.append(f"  - 감액: {r.guard_detail}")
    else:
        lines.append("* 주문 체결: 없음")
    if blocked:
        for r in blocked[:8]:
            detail = r.guard_detail or r.skip or r.error or "차단"
            lines.append(f"- 가드 차단: {r.label} - {detail}")
    else:
        lines.append("- 가드 차단: 없음")
    for r in rows:
        if r.ord_no or r in blocked:
            continue
        if r.skip:
            extra = f" ({r.cap_reason})" if r.cap_reason else ""
            lines.append(f"* 스킵: {r.label} — {r.skip}{extra}")
        elif r.error:
            lines.append(f"* 실패: {r.label} — {r.error}")
    lines += [
        "> 요약: 한투 매수 경로에 공통 진입 가드 및 섹터 리스크 게이트 적용 완료",
        SEP,
    ]
    return "\n".join(lines)
