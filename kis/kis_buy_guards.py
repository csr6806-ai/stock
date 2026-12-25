"""한투 매수 경로 공통 entry_guard · portfolio_risk 게이트."""

from __future__ import annotations

from dataclasses import dataclass

from kis.kis_adapter import KisGuardSnapshot, build_guard_snapshot
from trading.entry_guard import SOURCE_AUTO, GuardResult, check_entry_from_snapshot, record_entry
from trading.portfolio_manager import Portfolio
from trading.portfolio_risk import ACTION_REJECT, risk_manager
from utils.settings import get_entry_guard, get_kis


@dataclass
class KisGateOutcome:
    blocked: bool
    scale: float = 1.0
    guard_status: str = "pass"
    guard_detail: str = ""
    qty: int = 0
    alloc: int = 0
    rr: float | None = None
    guard: GuardResult | None = None


def _rr_from_guard(guard: GuardResult | None) -> float | None:
    if guard is None:
        return None
    report = guard.rr_report
    if report is None:
        for c in guard.checks:
            if getattr(c, "rr_report", None) is not None:
                report = c.rr_report
                break
    if report is None:
        return None
    for attr in ("net_rr", "rr", "ratio"):
        val = getattr(report, attr, None)
        if val is not None:
            try:
                return float(val)
            except (TypeError, ValueError):
                continue
    return None


def kis_auto_buy_settings() -> dict:
    """kis_auto_buy 기본값 + settings.json. 키 누락은 코드 기본값."""
    from utils.settings import DEFAULT_FILE, load_json, load_settings

    merged: dict = {
        "max_down_drift_pct": 2.0,
        "portfolio_missing_policy": "soft_half",
        "score_pacing_sec": 0.08,
    }
    try:
        merged.update(load_json(DEFAULT_FILE).get("kis_auto_buy") or {})
    except Exception:
        pass
    try:
        merged.update(load_settings().get("kis_auto_buy") or {})
    except Exception:
        pass
    return merged


def _missing_portfolio_policy(kis_cfg: dict) -> str:
    extra = kis_auto_buy_settings()
    raw = str(
        kis_cfg.get("portfolio_missing_policy")
        or extra.get("portfolio_missing_policy")
        or "soft_half"
    ).strip().lower()
    if raw not in ("warn_pass", "soft_half", "block"):
        return "soft_half"
    return raw


def evaluate_kis_buy_gates(
    code: str,
    name: str,
    *,
    price: int,
    qty: int,
    alloc: int,
    portfolio: Portfolio | None,
    pending: list[tuple[str, int]] | None = None,
    markets: dict | None = None,
    snap: KisGuardSnapshot | None = None,
    max_qty_cap: int | None = None,
    qty_fn=None,
) -> KisGateOutcome:
    """주문 직전 공통 가드. blocked=True 이면 주문 금지."""
    kis_cfg = get_kis()
    eg = get_entry_guard()
    try:
        soft_scale = max(0.1, min(1.0, float(eg.get("near_miss_scale", 0.5))))
    except (TypeError, ValueError):
        soft_scale = 0.5
    out = KisGateOutcome(blocked=False, qty=qty, alloc=alloc, scale=1.0)
    pending = list(pending or [])
    markets = markets or {}

    if bool(kis_cfg.get("enforce_entry_guard", True)):
        try:
            snap = snap or build_guard_snapshot(code, name=name)
        except Exception as exc:
            print(f"[kis_buy_guards] 스냅샷 실패 {code}: {exc}", flush=True)
            if bool(kis_cfg.get("guard_fail_closed", True)):
                out.blocked = True
                out.guard_status = "block"
                out.guard_detail = "진입 스냅샷 실패"
                out.qty = 0
                return out
            snap = None
        if snap is None:
            out.blocked = True
            out.guard_status = "block"
            out.guard_detail = "진입 스냅샷 없음"
            out.qty = 0
            return out
        if price <= 0:
            price = int(snap.price or 0)
        upper = int(snap.upper or 0)
        guard = check_entry_from_snapshot(
            code,
            price,
            max(qty, 1),
            source=SOURCE_AUTO,
            name=name or snap.name,
            upper=upper,
            daily=snap.daily,
            minutes=snap.minutes,
            strength=snap.strength,
            book=snap.book,
            market_code=snap.market_code,
            markets=markets,
            fail_closed=bool(kis_cfg.get("guard_fail_closed", True)),
            fetch_errors=snap.errors,
            entry_scope="kis",
            new_entry=not (
                portfolio is not None
                and portfolio.position(code) is not None
                and int(getattr(portfolio.position(code), "qty", 0) or 0) > 0
            ),
        )
        out.guard = guard
        out.rr = _rr_from_guard(guard)
        out.guard_status = guard.verdict
        if guard.verdict == "block":
            out.blocked = True
            out.guard_detail = guard.brief or "진입 필터 차단"
            out.qty = 0
            return out
        if guard.soft_passes:
            out.scale = min(out.scale, soft_scale)
            labels = "·".join(c.label for c in guard.soft_passes)
            out.guard_detail = f"근접완화 {labels} ×{out.scale:g}"
            out.guard_status = "soft"

    if bool(kis_cfg.get("enforce_portfolio_risk", True)) and alloc > 0:
        if portfolio is None:
            policy = _missing_portfolio_policy(kis_cfg)
            print(
                f"[kis_buy_guards] 잔고 스냅샷 없음 · portfolio_missing_policy={policy}",
                flush=True,
            )
            if policy == "block":
                out.blocked = True
                out.guard_status = "block"
                out.guard_detail = "잔고 스냅샷 없음"
                out.qty = 0
                return out
            if policy == "soft_half":
                out.scale = min(out.scale, 0.5)
                out.guard_status = "soft"
                note = "잔고 없음 · 절반 축소"
                out.guard_detail = (
                    f"{out.guard_detail} / {note}".strip(" /") if out.guard_detail else note
                )
        else:
            risk_input_alloc = int(alloc * out.scale)
            try:
                decision = risk_manager().evaluate_buy(
                    portfolio,
                    code,
                    risk_input_alloc,
                    markets=markets,
                    pending=pending,
                    name=name,
                    soft=True,
                )
            except Exception as exc:
                print(f"[kis_buy_guards] portfolio risk 실패 {code}: {exc}", flush=True)
                out.blocked = True
                out.guard_status = "block"
                out.guard_detail = "포트폴리오 리스크 조회 실패"
                out.qty = 0
                return out
            if decision.rejected or decision.action == ACTION_REJECT or decision.allowed <= 0:
                out.blocked = True
                out.guard_status = "block"
                reason = decision.message or "섹터/시황 비중 제한"
                out.guard_detail = (
                    f"{out.guard_detail} / {reason}".strip(" /") if out.guard_detail else reason
                )
                out.qty = 0
                return out
            if decision.allowed < risk_input_alloc:
                risk_scale = decision.allowed / alloc if alloc else 1.0
                out.scale = min(out.scale, max(0.0, risk_scale))
                if out.guard_status == "pass":
                    out.guard_status = "soft"
                note = decision.message or f"비중 축소 → {decision.allowed:,}원"
                out.guard_detail = (
                    f"{out.guard_detail} / {note}".strip(" /") if out.guard_detail else note
                )

    scaled_alloc = max(0, int(alloc * out.scale))
    out.alloc = scaled_alloc
    if price > 0 and qty_fn is not None:
        try:
            out.qty = int(qty_fn(scaled_alloc, price))
        except Exception as exc:
            print(f"[kis_buy_guards] qty_fn 실패: {exc}", flush=True)
            out.qty = scaled_alloc // price
    elif price > 0:
        out.qty = scaled_alloc // price
    else:
        out.qty = 0
    if max_qty_cap is not None:
        out.qty = min(out.qty, max(0, int(max_qty_cap)))
    if out.qty < 1:
        out.blocked = True
        out.guard_status = "block"
        out.guard_detail = out.guard_detail or "수량 0(한도/수수료 반영)"
        if "수량 0" not in (out.guard_detail or ""):
            out.guard_detail = f"{out.guard_detail} / 수량 0(한도/수수료 반영)".strip(" /")
    return out


def note_entry_success(code: str, *, new_entry: bool = True) -> None:
    try:
        record_entry(code, scope="kis", new_entry=new_entry)
    except Exception as exc:
        print(f"[kis_buy_guards] record_entry: {exc}", flush=True)


def try_markets() -> dict:
    """시황 조회 실패 시 빈 dict (중립 한도 폴백)."""
    try:
        from trading.market_analyzer import get_market_status

        return get_market_status("") or {}
    except Exception as exc:
        print(f"[kis_buy_guards] 시황 조회 실패: {exc}", flush=True)
        return {}
