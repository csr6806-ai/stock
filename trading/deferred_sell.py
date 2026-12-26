"""장외 watch/auto sell 진단 → 장 개시 후 승인 대기 유예(Defer).

장 개시 시 잔고·수량 재검증 후, 방향성 비대칭 드리프트로 급락은 긴급 상향(escalate),
위험 트랙 상방 반등은 무효화, 익절 트랙 상방은 재진단한다.
open_guard_until 중에는 하한선 긴급건만 즉시 처리하고 나머지는 파일에 유지한다.
"""

from __future__ import annotations

import json
import math
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from utils.settings import get_auto_sell_settings, load_settings

_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "deferred_sells.json"
_lock = threading.RLock()


def _empty() -> dict:
    return {"items": []}


def _load() -> dict:
    if not _FILE.is_file():
        return _empty()
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return _empty()
    return data


def _save(data: dict) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, _FILE)


def _pending_to_dict(p) -> dict:
    return {
        "code": p.code,
        "name": p.name,
        "qty": int(p.qty),
        "avg_price": int(p.avg_price),
        "price": int(p.price),
        "score": int(p.score),
        "sell_type": p.sell_type,
        "thirds": int(p.thirds),
        "held_qty": int(p.held_qty),
        "step_from": int(p.step_from),
        "step_to": int(p.step_to),
        "base_qty": int(p.base_qty),
        "kind": getattr(p, "kind", "") or "",
        "escalate": bool(getattr(p, "escalate", False)),
        "queued_at": str(getattr(p, "queued_at", "") or ""),
        "plan_ref_price": int(getattr(p, "plan_ref_price", 0) or p.price or 0),
    }


def _dict_to_pending(d: dict):
    from trading.auto_sell import PendingSell

    return PendingSell(
        code=str(d["code"]),
        name=str(d.get("name") or ""),
        qty=int(d.get("qty") or 0),
        avg_price=int(d.get("avg_price") or 0),
        price=int(d.get("price") or 0),
        score=int(d.get("score") or 0),
        sell_type=str(d.get("sell_type") or ""),
        thirds=int(d.get("thirds") or 3),
        held_qty=int(d.get("held_qty") or 0),
        step_from=int(d.get("step_from") or 0),
        step_to=int(d.get("step_to") or 3),
        base_qty=int(d.get("base_qty") or 0),
        kind=str(d.get("kind") or ""),
        escalate=bool(d.get("escalate", False)),
        queued_at=str(d.get("queued_at") or ""),
        plan_ref_price=int(d.get("plan_ref_price") or d.get("price") or 0),
    )


def save_deferred(
    *,
    source: str,
    pending: list,
    closed_reason: str = "",
    group: str = "",
    codes: list[str] | None = None,
) -> str | None:
    """장외 매도 대상을 유예 저장. 설정이 꺼져 있거나 pending 없으면 None."""
    cfg = get_auto_sell_settings()
    if not cfg.get("defer_when_closed", True) or not pending:
        return None
    defer_id = uuid.uuid4().hex[:10]
    now = datetime.now()
    ttl = int(cfg.get("defer_ttl_hours", 18))
    created = now.isoformat(timespec="seconds")
    stamped = []
    for p in pending:
        try:
            if not getattr(p, "queued_at", ""):
                p.queued_at = created
            if not int(getattr(p, "plan_ref_price", 0) or 0):
                p.plan_ref_price = int(p.price or 0)
        except Exception:
            pass
        stamped.append(_pending_to_dict(p))
    entry = {
        "id": defer_id,
        "created_at": created,
        "expires_at": (now + timedelta(hours=ttl)).isoformat(timespec="seconds"),
        "source": source,
        "group": group,
        "codes": list(codes or []),
        "market_closed": True,
        "closed_reason": closed_reason,
        "orders": stamped,
    }
    with _lock:
        data = _load()
        data["items"] = [i for i in data["items"] if isinstance(i, dict)]
        data["items"].append(entry)
        _save(data)
    _note_signal(source, pending, f"deferred id={defer_id}")
    print(f"[deferred_sell] 저장 id={defer_id} source={source} n={len(pending)}", flush=True)
    return defer_id


def list_deferred() -> list[dict]:
    with _lock:
        return list(_load().get("items") or [])


def remove_deferred(defer_id: str) -> bool:
    with _lock:
        data = _load()
        before = len(data["items"])
        data["items"] = [i for i in data["items"] if str(i.get("id")) != defer_id]
        if len(data["items"]) == before:
            return False
        _save(data)
        return True


def _price_drift_pct(snap_price: int, live_price: int) -> float:
    """하위 호환 — 절댓값 드리프트(%)."""
    return abs(_signed_drift_pct(snap_price, live_price))


def _signed_drift_pct(snap_price: int, live_price: int) -> float:
    """부호 있는 등락률 (%) = (live - snap) / snap * 100."""
    if snap_price <= 0 or live_price <= 0:
        return 0.0
    return (live_price - snap_price) / snap_price * 100.0


def _is_profit_track(order) -> bool:
    st = getattr(order, "sell_type", "") or ""
    if "손절" in st or "악재" in st:
        return False
    return "익절" in st


def _is_hard_floor_breach(order, live_price: int, cfg: dict | None = None) -> bool:
    """평단 대비 hard_floor_pct 이하 급락이면 장초반에도 즉시 처리."""
    from trading.exit_policy import final_levels_pct

    avg = int(getattr(order, "avg_price", 0) or 0)
    live = int(live_price or 0)
    if avg <= 0 or live <= 0:
        return False
    floor_pct, _ = final_levels_pct(cfg)
    ret = (live / avg - 1.0) * 100.0
    return ret <= -float(floor_pct)


_KST = ZoneInfo("Asia/Seoul")


def _legacy_invalidate_pct(cfg: dict) -> float | None:
    """0 이하·파싱 실패는 대칭 폴백에 쓰지 않는다."""
    if "defer_invalidate_pct" not in cfg:
        return None
    try:
        legacy = abs(float(cfg.get("defer_invalidate_pct")))
    except (TypeError, ValueError):
        return 3.0
    if legacy <= 0:
        return None
    return legacy


def _asymmetric_bounds(cfg: dict) -> tuple[float, float]:
    """(up_pct, down_pct). 신규 키 우선 · 없으면 레거시 defer_invalidate_pct 대칭."""
    legacy = _legacy_invalidate_pct(cfg)
    up_default = legacy if legacy is not None else 2.5
    down_default = -legacy if legacy is not None else -2.0
    try:
        raw_up = cfg.get(
            "defer_invalidate_up_pct",
            cfg.get("defer_up_invalidate_pct", up_default),
        )
        up = float(raw_up)
    except (TypeError, ValueError):
        up = 2.5
    if up <= 0:
        up = 2.5
    try:
        raw_down = cfg.get(
            "defer_invalidate_down_pct",
            cfg.get("defer_down_escalate_pct", down_default),
        )
        down = float(raw_down)
    except (TypeError, ValueError):
        down = -2.0
    if down == 0:
        down = -2.0
    elif down > 0:
        down = -abs(down)
    return up, down


def _to_epoch(raw) -> float | None:
    """ISO·epoch·datetime → epoch. naive 는 Asia/Seoul 로 해석."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
        return value if math.isfinite(value) else None
    if isinstance(raw, datetime):
        dt = raw
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_KST)
        return dt.timestamp()
    text = str(raw).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    normalized = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        try:
            dt = datetime.fromisoformat(text[:19])
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_KST)
    return dt.timestamp()


def infer_defer_reason(order) -> str:
    """PendingSell → hard_stop|soft_exit_escalate|trailing|rebalance|take_profit."""
    if getattr(order, "escalate", False):
        return "hard_stop"
    kind = str(getattr(order, "kind", "") or "")
    if kind == "rebalance":
        return "rebalance"
    st = str(getattr(order, "sell_type", "") or "")
    if any(k in st for k in ("절대 손절", "개별 악재", "최후 손절", "하한")):
        return "hard_stop"
    if "소프트" in st or "escalate" in st.lower() or "긴급" in st:
        return "soft_exit_escalate"
    if "익절" in st:
        return "take_profit"
    return "trailing"


@dataclass
class DeferEvalResult:
    action: str  # ESCALATE_SELL | INVALIDATE_REBOUND | RECHECK_REQUIRED | EXECUTE_SELL | HOLD_CANCEL
    priority: str  # P0_EMERGENCY | P1_NORMAL | P2_REBALANCE
    age_sec: float
    drift_pct: float
    detail: str
    reason: str = ""


def evaluate_deferred_item(
    *,
    plan_ref_price: int | float,
    current_price: int | float,
    queued_ts: float | datetime | str | None,
    reason: str = "trailing",
    now_ts: float | datetime | None = None,
    cfg: dict | None = None,
    soft_exit_escalate_enabled: bool | None = None,
) -> DeferEvalResult:
    """유예 매도 신선도·상하방 비대칭 재진단 (엄격 우선순위).

    Fail-safe: plan/current/queued 이상 → RECHECK_REQUIRED (예외 미발생).
    """
    cfg = cfg or get_auto_sell_settings()
    up, down = _asymmetric_bounds(cfg)
    try:
        freshness_sec = float(cfg.get("execute_freshness_sec", 180))
    except (TypeError, ValueError):
        freshness_sec = 180.0
    soft_on = (
        bool(cfg.get("soft_exit_escalate_enabled", True))
        if soft_exit_escalate_enabled is None
        else bool(soft_exit_escalate_enabled)
    )
    fresh_down = bool(cfg.get("defer_fresh_down_escalate", True))
    reason = str(reason or "trailing").strip() or "trailing"

    now_epoch = _to_epoch(now_ts) if now_ts is not None else datetime.now(_KST).timestamp()
    if now_epoch is None:
        now_epoch = datetime.now().timestamp()
    queued_epoch = _to_epoch(queued_ts)
    try:
        plan = float(plan_ref_price or 0)
        live = float(current_price or 0)
    except (TypeError, ValueError):
        plan, live = 0.0, 0.0

    if plan <= 0 or live <= 0 or queued_epoch is None:
        print(
            f"[deferred_sell] evaluate fail-safe plan={plan} live={live} queued={queued_ts!r}",
            flush=True,
        )
        return DeferEvalResult(
            "RECHECK_REQUIRED",
            "P1_NORMAL",
            0.0,
            0.0,
            "계획가·현재가·대기시각 부족 → 재진단",
            reason=reason,
        )

    age_sec = max(0.0, now_epoch - queued_epoch)
    drift_pct = (live - plan) / plan * 100.0

    # 1) 긴급 / 하드스톱 / 소프트 에스컬레이션 · 하방 급락
    if reason in ("hard_stop", "soft_exit_escalate") or (soft_on and drift_pct <= down):
        return DeferEvalResult(
            "ESCALATE_SELL",
            "P0_EMERGENCY",
            age_sec,
            drift_pct,
            f"긴급 {reason} drift={drift_pct:+.2f}%≤{down:g}% 또는 hard/soft",
            reason=reason,
        )

    stale = age_sec > freshness_sec
    if stale:
        if drift_pct >= up:
            return DeferEvalResult(
                "INVALIDATE_REBOUND",
                "P1_NORMAL",
                age_sec,
                drift_pct,
                f"신선도 만료·반등 {drift_pct:+.2f}%≥+{up:g}%",
                reason=reason,
            )
        if drift_pct <= down:
            return DeferEvalResult(
                "ESCALATE_SELL",
                "P0_EMERGENCY",
                age_sec,
                drift_pct,
                f"신선도 만료·급락 {drift_pct:+.2f}%≤{down:g}%",
                reason=reason,
            )
        # 중간대: 재진단 · 리밸런스는 취소 선호
        if reason == "rebalance":
            return DeferEvalResult(
                "HOLD_CANCEL",
                "P2_REBALANCE",
                age_sec,
                drift_pct,
                f"신선도 만료·리밸런스 보류 drift={drift_pct:+.2f}%",
                reason=reason,
            )
        return DeferEvalResult(
            "RECHECK_REQUIRED",
            "P1_NORMAL",
            age_sec,
            drift_pct,
            f"신선도 만료·중간대 drift={drift_pct:+.2f}% → 재진단(fail-safe 손절계 실행)",
            reason=reason,
        )

    # Fresh · 소프트 에스컬레이션이 꺼져 있어도 하방 급락은 긴급 상향
    if fresh_down and drift_pct <= down:
        return DeferEvalResult(
            "ESCALATE_SELL",
            "P0_EMERGENCY",
            age_sec,
            drift_pct,
            f"신선·급락 {drift_pct:+.2f}%≤{down:g}%",
            reason=reason,
        )

    # Fresh
    if drift_pct >= up and reason not in ("take_profit", "rebalance"):
        return DeferEvalResult(
            "INVALIDATE_REBOUND",
            "P1_NORMAL",
            age_sec,
            drift_pct,
            f"신선·반등 무효화 {drift_pct:+.2f}%≥+{up:g}%",
            reason=reason,
        )
    priority = "P2_REBALANCE" if reason == "rebalance" else "P1_NORMAL"
    return DeferEvalResult(
        "EXECUTE_SELL",
        priority,
        age_sec,
        drift_pct,
        f"신선 실행 drift={drift_pct:+.2f}%",
        reason=reason,
    )


_OUTCOME_PATH = Path(__file__).resolve().parent.parent / "logs" / "review" / "deferred_sell_outcomes.jsonl"


def record_defer_outcome(
    *,
    status: str,
    code: str = "",
    name: str = "",
    plan_ref_price: float = 0,
    current_price: float = 0,
    close_price: float | None = None,
    priority: str = "",
    reason: str = "",
    detail: str = "",
    budget_blocked_krw: float = 0,
    qty: int = 0,
) -> None:
    """유예·예산 판정 결과 append (사후 복기용)."""
    plan = float(plan_ref_price or 0)
    close = float(close_price) if close_price is not None else float(current_price or 0)
    close_vs_plan = ((close - plan) / plan * 100.0) if plan > 0 and close > 0 else None
    row = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "date": f"{datetime.now():%Y-%m-%d}",
        "status": status,  # executed|escalated_sell|invalidated_rebound|budget_deferred|recheck|hold_cancel
        "code": str(code or ""),
        "name": str(name or ""),
        "plan_ref_price": plan,
        "current_price": float(current_price or 0),
        "close_price": close,
        "close_vs_plan_pct": None if close_vs_plan is None else round(close_vs_plan, 4),
        "priority": priority,
        "reason": reason,
        "detail": str(detail or "")[:400],
        "budget_blocked_krw": float(budget_blocked_krw or 0),
        "qty": int(qty or 0),
    }
    try:
        _OUTCOME_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _OUTCOME_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"[deferred_sell] outcome log: {exc}", flush=True)


_REVIEW_DEFAULTS = {
    "summary_days": 14,
    "min_samples_for_hint": 5,
    "escalate_ratio_warn_pct": 45.0,
    "invalidate_ratio_warn_pct": 40.0,
    "stale_ratio_warn_pct": 35.0,
}

_STATUS_TO_ACTION = {
    "executed": "EXECUTE_SELL",
    "escalated_sell": "ESCALATE_SELL",
    "escalated_drop": "ESCALATE_SELL",
    "invalidated_rebound": "INVALIDATE_REBOUND",
    "hold_cancel": "HOLD_CANCEL",
    "rediagnose_dropped": "RECHECK_REQUIRED",
    "rediagnose_failed": "RECHECK_REQUIRED",
    "recheck": "RECHECK_REQUIRED",
    "recheck_required": "RECHECK_REQUIRED",
    "deferred_expired": "deferred_expired",
    "deferred_invalidated": "deferred_invalidated",
}

_ACTION_ORDER = (
    "ESCALATE_SELL",
    "EXECUTE_SELL",
    "INVALIDATE_REBOUND",
    "HOLD_CANCEL",
    "RECHECK_REQUIRED",
    "deferred_expired",
    "deferred_invalidated",
)


def _review_cfg(cfg: dict | None = None) -> dict:
    merged = dict(_REVIEW_DEFAULTS)
    if isinstance(cfg, dict):
        merged.update(cfg)
        return merged
    try:
        block = load_settings().get("deferred_sell_review") or {}
    except Exception:
        block = {}
    if isinstance(block, dict):
        merged.update(block)
    return merged


def _finite_float(raw) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


def _row_date(row: dict) -> str:
    date = str(row.get("date") or "").strip()
    if len(date) >= 10 and date[4] == "-" and date[7] == "-":
        return date[:10]
    at = str(row.get("at") or "").strip()
    if len(at) >= 10 and at[4] == "-" and at[7] == "-":
        return at[:10]
    return ""


def load_defer_outcomes(
    *,
    days: int | None = 7,
    max_items: int = 200,
    path: Path | None = None,
) -> list[dict]:
    """유예 매도 결과 JSONL 로드. 손상 줄·비-dict·잘못된 날짜는 건너뛴다.

    무인자 호출은 기존과 같이 최근 7일·최대 200건을 유지한다.
    days=None 이면 기간 필터 없이 유효 행을 반환한다.
    """
    target = Path(path) if path is not None else _OUTCOME_PATH
    if not target.is_file():
        return []
    since = ""
    if days is not None:
        try:
            window = max(1, int(days))
        except (TypeError, ValueError):
            window = 7
        since = (datetime.now() - timedelta(days=window)).strftime("%Y-%m-%d")
    out: list[dict] = []
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        text = str(line or "").strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        row_date = _row_date(row)
        if since:
            if not row_date or row_date < since:
                continue
        out.append(row)
    if max_items is None:
        return out
    try:
        cap = int(max_items)
    except (TypeError, ValueError):
        cap = 200
    if cap <= 0:
        return out
    return out[-cap:]


def _action_of(row: dict) -> str:
    raw = str(row.get("action") or "").strip()
    if raw:
        return raw
    status = str(row.get("status") or "").strip()
    return _STATUS_TO_ACTION.get(status, status or "unknown")


def _drift_of(row: dict) -> float | None:
    for key in ("drift_pct", "close_vs_plan_pct"):
        val = _finite_float(row.get(key))
        if val is not None:
            return val
    return None


def _age_of(row: dict) -> float | None:
    return _finite_float(row.get("age_sec"))


def _is_stale(row: dict, freshness_sec: float) -> bool:
    if "stale" in row:
        return bool(row.get("stale"))
    age = _age_of(row)
    if age is None:
        detail = str(row.get("detail") or "")
        return "신선도" in detail
    return age > freshness_sec


def summarize_defer_outcomes(
    records: list[dict] | None = None,
    *,
    days: int = 14,
    cfg: dict | None = None,
) -> dict:
    """행동별·사유별 유예 매도 사후 집계. 빈 입력은 예외 없이 빈 요약을 반환."""
    review = _review_cfg(cfg)
    try:
        window = int(days if days is not None else review.get("summary_days", 14))
    except (TypeError, ValueError):
        window = 14
    window = max(1, window)
    if records is None:
        rows = load_defer_outcomes(days=window, max_items=10_000)
    else:
        rows = [r for r in records if isinstance(r, dict)]

    try:
        freshness = float(get_auto_sell_settings().get("execute_freshness_sec", 180))
    except Exception:
        freshness = 180.0
    if not math.isfinite(freshness) or freshness < 0:
        freshness = 180.0

    total = len(rows)
    by_action: dict[str, dict] = {}
    by_reason: dict[str, dict] = {}
    stale_n = 0
    action_acc: dict[str, dict] = {}
    reason_acc: dict[str, int] = {}

    for row in rows:
        action = _action_of(row)
        reason = str(row.get("reason") or "").strip() or "unknown"
        bucket = action_acc.setdefault(action, {"count": 0, "drifts": [], "ages": [], "stale": 0})
        bucket["count"] += 1
        drift = _drift_of(row)
        if drift is not None:
            bucket["drifts"].append(drift)
        age = _age_of(row)
        if age is not None:
            bucket["ages"].append(age)
        if _is_stale(row, freshness):
            bucket["stale"] += 1
            stale_n += 1
        reason_acc[reason] = reason_acc.get(reason, 0) + 1

    def _avg(vals: list[float]) -> float | None:
        if not vals:
            return None
        return round(sum(vals) / len(vals), 2)

    for action, bucket in action_acc.items():
        count = int(bucket["count"])
        by_action[action] = {
            "count": count,
            "ratio_pct": round(count / total * 100.0, 1) if total else 0.0,
            "avg_drift_pct": _avg(bucket["drifts"]),
            "avg_age_sec": _avg(bucket["ages"]),
            "stale_ratio_pct": round(bucket["stale"] / count * 100.0, 1) if count else 0.0,
        }
    for reason, count in reason_acc.items():
        by_reason[reason] = {
            "count": count,
            "ratio_pct": round(count / total * 100.0, 1) if total else 0.0,
        }

    hints: list[str] = []
    try:
        min_samples = int(review.get("min_samples_for_hint", 5))
    except (TypeError, ValueError):
        min_samples = 5
    if total >= max(1, min_samples):
        def _ratio(action: str) -> float:
            info = by_action.get(action) or {}
            try:
                return float(info.get("ratio_pct") or 0.0)
            except (TypeError, ValueError):
                return 0.0

        try:
            esc_warn = float(review.get("escalate_ratio_warn_pct", 45.0))
        except (TypeError, ValueError):
            esc_warn = 45.0
        try:
            inv_warn = float(review.get("invalidate_ratio_warn_pct", 40.0))
        except (TypeError, ValueError):
            inv_warn = 40.0
        try:
            stale_warn = float(review.get("stale_ratio_warn_pct", 35.0))
        except (TypeError, ValueError):
            stale_warn = 35.0
        if _ratio("ESCALATE_SELL") >= esc_warn:
            hints.append("에스컬레이션 비율 높음 - defer_invalidate_down_pct(-2.0%) 과민 여부 점검")
        if _ratio("INVALIDATE_REBOUND") >= inv_warn:
            hints.append("반등 무효화 비율 높음 - defer_invalidate_up_pct(2.5%) 및 유예 사유 정합성 점검")
        stale_ratio = (stale_n / total * 100.0) if total else 0.0
        if stale_ratio >= stale_warn:
            hints.append("신선도 만료 비율 높음 - execute_freshness_sec(180초) 및 재진단 주기 점검")
        if not hints:
            hints.append("유예 매도 임계치 균형 양호")

    return {
        "days": window,
        "total": total,
        "corrupt_skipped": 0,
        "stale_count": stale_n,
        "stale_ratio_pct": round(stale_n / total * 100.0, 1) if total else 0.0,
        "by_action": by_action,
        "by_reason": by_reason,
        "hints": hints,
        "executed": int((by_action.get("EXECUTE_SELL") or {}).get("count") or 0),
        "escalated": int((by_action.get("ESCALATE_SELL") or {}).get("count") or 0),
        "hold_cancel": int((by_action.get("HOLD_CANCEL") or {}).get("count") or 0),
        "rediagnose_dropped": sum(
            1 for row in rows if str(row.get("status") or "") == "rediagnose_dropped"
        ),
        "rediagnose_failed": sum(
            1 for row in rows if str(row.get("status") or "") == "rediagnose_failed"
        ),
    }


def format_defer_outcomes_report(summary: dict) -> str:
    """유예 매도 사후 복기 텔레그램 요약. 이모지 없음."""
    summary = summary if isinstance(summary, dict) else {}
    days = summary.get("days") or 14
    total = int(summary.get("total") or 0)
    stale_n = int(summary.get("stale_count") or 0)
    stale_pct = summary.get("stale_ratio_pct")
    try:
        stale_pct_f = float(stale_pct or 0.0)
    except (TypeError, ValueError):
        stale_pct_f = 0.0
    lines = [
        f"[1] 유예 매도 사후 복기 요약 (최근 {days}일)",
        "====================",
        f"* 전체 집계: {total}건 (신선도 만료 {stale_n}건 / {stale_pct_f:.1f}%)",
        "* 행동별 분포:",
    ]
    by_action = summary.get("by_action") if isinstance(summary.get("by_action"), dict) else {}
    shown = set()
    ordered = [a for a in _ACTION_ORDER if a in by_action] + [
        a for a in by_action.keys() if a not in _ACTION_ORDER
    ]
    if not ordered:
        lines.append("  - 없음")
    for action in ordered:
        info = by_action.get(action) or {}
        count = int(info.get("count") or 0)
        ratio = info.get("ratio_pct")
        try:
            ratio_f = float(ratio or 0.0)
        except (TypeError, ValueError):
            ratio_f = 0.0
        drift = info.get("avg_drift_pct")
        age = info.get("avg_age_sec")
        drift_txt = "n/a" if drift is None else f"{float(drift):+.2f}%"
        age_txt = "n/a" if age is None else f"{float(age):.0f}s"
        lines.append(
            f"  - {action}: {count}건 ({ratio_f:.1f}%) / 평균 드리프트 {drift_txt} / 평균 대기 {age_txt}"
        )
        shown.add(action)
    by_reason = summary.get("by_reason") if isinstance(summary.get("by_reason"), dict) else {}
    if by_reason:
        parts = [
            f"{reason} {int((info or {}).get('count') or 0)}건"
            for reason, info in by_reason.items()
        ]
        lines.append("* 사유별 분포: " + " / ".join(parts))
    else:
        lines.append("* 사유별 분포: 없음")
    hints = summary.get("hints") if isinstance(summary.get("hints"), list) else []
    if hints:
        for hint in hints:
            lines.append(f"> 진단: {hint}")
    else:
        lines.append("> 진단: 표본 부족" if total else "> 진단: 집계 대상 없음")
    return "\n".join(lines)


def _classify_defer_drift(order, live_price: int, cfg: dict | None = None) -> tuple[str, str]:
    """방향성·트랙 기반 판정 → (keep|escalate|invalidate, 사유)."""
    cfg = cfg or get_auto_sell_settings()
    snap = int(getattr(order, "price", 0) or 0)
    live = int(live_price or 0)
    signed = _signed_drift_pct(snap, live)
    up, down = _asymmetric_bounds(cfg)

    if signed <= down:
        return "escalate", f"갭하락 {signed:+.2f}%≤{down:g}% → 긴급 상향"

    if signed >= up:
        if _is_profit_track(order):
            return "keep", f"익절 갭상승 {signed:+.2f}%≥+{up:g}% → 재진단"
        avg = int(getattr(order, "avg_price", 0) or 0)
        if avg > 0 and live >= avg:
            return (
                "invalidate",
                f"스냅샷 대비 {signed:+.2f}% 회복(본절↑) → 청산 보류·트레일 이관",
            )
        return "keep", f"위험 갭상승 {signed:+.2f}% (아직 손실) → 재진단"

    return "keep", f"드리프트 {signed:+.2f}% 허용"


def activate_deferred_sells(host: str) -> int:
    """장 개시 후 유예건 재검증(±재진단) → pending 등록. 활성화한 주문 건수 반환."""
    from telegram.tel_send import send_message
    from trading.auto_sell import (
        AutoSellError,
        clear_pending,
        fetch_holdings,
        has_pending,
        set_pending,
        sort_pending_urgency,
    )
    from trading.exit_policy import in_open_guard
    from utils.stock_blacklist import trade_block_reason

    cfg = get_auto_sell_settings()
    timeout = int(cfg.get("confirm_timeout_sec", 300))
    rediagnose = bool(cfg.get("defer_rediagnose", True))
    respect_guard = bool(cfg.get("defer_respect_open_guard", True))
    now = datetime.now()
    open_guard = respect_guard and in_open_guard(now)

    with _lock:
        data = _load()
        remaining: list[dict] = []
        candidates: list[tuple[dict, list]] = []
        for item in data.get("items") or []:
            if not isinstance(item, dict):
                continue
            expires = str(item.get("expires_at") or "")
            try:
                exp_dt = datetime.fromisoformat(expires) if expires else None
            except ValueError:
                exp_dt = None
            orders = [_dict_to_pending(o) for o in item.get("orders") or []]
            if exp_dt and now > exp_dt:
                _note_signal(str(item.get("source") or "watch_sell"), orders, "deferred_expired")
                print(f"[deferred_sell] TTL 만료 id={item.get('id')}", flush=True)
                continue
            candidates.append((item, orders))
        if not candidates:
            data["items"] = remaining
            _save(data)
            return 0
        if has_pending():
            data["items"] = remaining + [item for item, _ in candidates]
            _save(data)
            print("[deferred_sell] 기존 pending 있어 유예 활성화 보류", flush=True)
            return 0

    try:
        holdings = {h.code: h for h in fetch_holdings(host)}
    except Exception as exc:
        print(f"[deferred_sell] 잔고 조회 실패 — 유예 유지: {exc}", flush=True)
        return 0

    # open_guard: 하한선 긴급건만 즉시, 나머지는 파일 유지
    if open_guard:
        emergency_items: list[tuple[dict, list]] = []
        hold_items: list[tuple[dict, list]] = []
        for item, orders in candidates:
            emerg, wait = [], []
            for p in orders:
                held = holdings.get(p.code)
                live = int(held.price or 0) if held is not None else 0
                if held is not None and held.qty > 0 and _is_hard_floor_breach(p, live):
                    emerg.append(p)
                else:
                    wait.append(p)
            if emerg:
                # 긴급만 처리 대상으로, 대기는 원본 item 복제해 유지
                emerg_item = dict(item)
                emerg_item["orders"] = [_pending_to_dict(p) for p in emerg]
                emergency_items.append((emerg_item, emerg))
            if wait:
                wait_item = dict(item)
                wait_item["orders"] = [_pending_to_dict(p) for p in wait]
                hold_items.append((wait_item, wait))
        if not emergency_items:
            with _lock:
                data = _load()
                # 후보 유지 (TTL 만료분만 이미 제외된 상태의 candidates)
                keep_ids = {str(item.get("id") or "") for item, _ in candidates}
                others = [i for i in (data.get("items") or []) if str(i.get("id") or "") not in keep_ids]
                data["items"] = others + [item for item, _ in candidates]
                _save(data)
            try:
                send_message(
                    "\n".join(
                        [
                            "====================",
                            "[1] 유예 매도 장개시 재검증 결과",
                            f"* 활성화: 총 0건 (장 초반 open_guard · 후보 {sum(len(o) for _, o in candidates)}건 유지)",
                            "* 상방 반등 무효화: 0건",
                            "- 긴급 상향 종목: 없음 (하한선 미이탈 · open_guard_until 이후 재활성화)",
                            "> 요약: 갭 하락 손절 누락 차단 및 장 초반 호가 보호 정합성 반영",
                            "====================",
                        ]
                    )
                )
            except Exception:
                pass
            print("[deferred_sell] open_guard — 하한 긴급 없음 · 유예 유지", flush=True)
            return 0
        candidates = emergency_items
        # 비긴급은 파일에 남겨 둠 (아래에서 emergency만 제거)
        held_back = hold_items
    else:
        held_back = []

    snap_orders: list = []
    invalid_notes: list[str] = []
    escalate_notes: list[str] = []
    pending_outcomes: dict[str, dict] = {}
    recorded_codes: set[str] = set()
    total_snap = 0
    for item, orders in candidates:
        defer_id = str(item.get("id") or "")
        src = str(item.get("source") or "watch_sell")
        for p in orders:
            total_snap += 1
            held = holdings.get(p.code)
            if held is None or held.qty <= 0:
                invalid_notes.append(f"{p.code} 미보유")
                _note_signal(src, [p], "deferred_invalidated · 미보유")
                continue
            blocked = trade_block_reason(p.code)
            if blocked:
                invalid_notes.append(f"{p.code} {blocked}")
                _note_signal(src, [p], f"deferred_invalidated · {blocked}")
                continue
            live = int(held.price or 0)
            plan_ref = int(p.price or 0)
            reason = infer_defer_reason(p)
            ev = evaluate_deferred_item(
                plan_ref_price=plan_ref,
                current_price=live,
                queued_ts=str(item.get("created_at") or ""),
                reason=reason,
                cfg=cfg,
            )
            # 레거시 트랙 보정: keep(미본절·익절 상방)은 반등 무효화로 덮지 않는다
            action, detail = _classify_defer_drift(p, live, cfg)
            if ev.action == "ESCALATE_SELL" or action == "escalate":
                action, detail = "escalate", ev.detail if ev.action == "ESCALATE_SELL" else detail
            elif action == "keep" and ev.action == "INVALIDATE_REBOUND":
                pass
            elif ev.action == "INVALIDATE_REBOUND":
                action, detail = "invalidate", ev.detail
            elif ev.action == "HOLD_CANCEL":
                action, detail = "hold_cancel", ev.detail
            signed = ev.drift_pct
            if action == "hold_cancel":
                invalid_notes.append(f"{p.code} {detail}")
                _note_signal(src, [p], f"deferred_hold_cancel · {detail}")
                record_defer_outcome(
                    status="hold_cancel",
                    code=p.code,
                    name=getattr(p, "name", "") or "",
                    plan_ref_price=plan_ref,
                    current_price=live,
                    priority=ev.priority,
                    reason=reason,
                    detail=detail,
                )
                recorded_codes.add(p.code)
                print(f"[deferred_sell] 보류 {p.code}: {detail}", flush=True)
                continue
            if action == "invalidate":
                invalid_notes.append(f"{p.code} {detail}")
                _note_signal(src, [p], f"deferred_invalidated · {detail}")
                record_defer_outcome(
                    status="invalidated_rebound",
                    code=p.code,
                    name=getattr(p, "name", "") or "",
                    plan_ref_price=plan_ref,
                    current_price=live,
                    priority=ev.priority,
                    reason=reason,
                    detail=detail,
                )
                recorded_codes.add(p.code)
                print(f"[deferred_sell] 스킵 {p.code}: {detail}", flush=True)
                continue
            qty = min(int(p.qty), int(held.qty))
            if qty < 1:
                continue
            p.qty = qty
            p.held_qty = held.qty
            p.avg_price = held.avg_price
            p.price = live or p.price
            if action == "escalate" or ev.priority == "P0_EMERGENCY":
                p.escalate = True
                escalate_notes.append(f"{p.name or p.code}({p.code}) {signed:+.2f}%")
                _note_signal(src, [p], f"deferred_escalate · {detail}")
                record_defer_outcome(
                    status="escalated_sell",
                    code=p.code,
                    name=getattr(p, "name", "") or "",
                    plan_ref_price=plan_ref,
                    current_price=live,
                    priority="P0_EMERGENCY",
                    reason=reason,
                    detail=detail,
                )
                recorded_codes.add(p.code)
            else:
                # 재진단 확정 전에는 executed 로 남기지 않는다
                pending_outcomes[p.code] = {
                    "name": getattr(p, "name", "") or "",
                    "plan_ref_price": plan_ref,
                    "current_price": live,
                    "priority": ev.priority,
                    "reason": reason,
                    "detail": detail,
                }
            snap_orders.append((src, defer_id, p))

    # 처리한 후보만 파일에서 제거 · open_guard 대기는 유지
    with _lock:
        data = _load()
        done_ids = {str(item.get("id") or "") for item, _ in candidates}
        kept = [i for i in (data.get("items") or []) if str(i.get("id") or "") not in done_ids]
        for item, _ in held_back:
            kept.append(item)
        data["items"] = kept
        _save(data)

    if not snap_orders:
        _notify_activate(
            0,
            total_snap,
            invalid_notes,
            [],
            timeout,
            rediagnose=rediagnose,
            escalate_notes=escalate_notes,
        )
        return 0

    escalate_codes = {p.code for _, _, p in snap_orders if getattr(p, "escalate", False)}
    source_by_code = {p.code: src for src, _, p in snap_orders}

    if rediagnose:
        codes = {p.code for _, _, p in snap_orders}
        from trading import auto_sell

        try:
            result = auto_sell.run_diagnosis(host, None, codes=codes)
        except AutoSellError as exc:
            _restore_candidates(candidates)
            _flush_pending_outcomes(
                pending_outcomes,
                recorded_codes,
                status="rediagnose_failed",
                detail="재진단 실패",
            )
            print(f"[deferred_sell] 재진단 실패 — 유예 유지: {exc}", flush=True)
            try:
                send_message(f"유예 매도 재진단 실패(복원 완료): {exc}")
            except Exception:
                pass
            return 0
        except Exception as exc:
            _restore_candidates(candidates)
            _flush_pending_outcomes(
                pending_outcomes,
                recorded_codes,
                status="rediagnose_failed",
                detail=f"재진단 예기치 않은 오류 {type(exc).__name__}",
            )
            print(
                f"[deferred_sell] 재진단 예기치 않은 오류 — 유예 유지: {type(exc).__name__}: {exc}",
                flush=True,
            )
            try:
                send_message(
                    f"유예 매도 재진단 예기치 않은 오류(복원 완료): {type(exc).__name__}: {exc}"
                )
            except Exception:
                pass
            return 0

        pending = [p for p in result.pending if p.code in codes]
        pending_codes = {p.code for p in pending}
        for p in pending:
            if p.code in escalate_codes:
                p.escalate = True
        # 급락 escalate 이 재진단에서 빠지면 스냅샷으로 강제 유지
        for src, defer_id, p in snap_orders:
            if p.escalate and p.code not in pending_codes:
                pending.append(p)
                pending_codes.add(p.code)
        dropped = codes - pending_codes
        for code in sorted(dropped):
            invalid_notes.append(f"{code} 재진단 철회")
            src = source_by_code.get(code, "watch_sell")
            _note_signal(src, [_stub(code)], "deferred_invalidated · 재진단 철회")
        _flush_pending_outcomes(
            pending_outcomes,
            recorded_codes,
            status="rediagnose_dropped",
            codes=set(dropped),
            detail="재진단 철회",
        )
        _flush_pending_outcomes(
            pending_outcomes,
            recorded_codes,
            status="executed",
            codes=set(pending_codes),
            detail="재진단 확정",
        )

        if get_auto_sell_settings().get("urgency_sort", True):
            pending = sort_pending_urgency(pending)
        clear_pending()
        if pending:
            set_pending(pending, result.timeout_sec or timeout)
            for p in pending:
                src = source_by_code.get(p.code, "watch_sell")
                tag = "긴급상향·재진단" if getattr(p, "escalate", False) else "재진단"
                _note_signal(src, [p], f"deferred_activated · {tag}")

        _notify_activate(
            len(pending),
            total_snap,
            invalid_notes,
            pending,
            result.timeout_sec or timeout,
            rediagnose=True,
            escalate_notes=escalate_notes,
        )
        return len(pending)

    pending_all = [p for _, _, p in snap_orders]
    _flush_pending_outcomes(
        pending_outcomes,
        recorded_codes,
        status="executed",
        detail="유예 활성화 확정",
    )
    if get_auto_sell_settings().get("urgency_sort", True):
        pending_all = sort_pending_urgency(pending_all)
    clear_pending()
    set_pending(pending_all, timeout)
    for src, defer_id, p in snap_orders:
        tag = "긴급상향" if getattr(p, "escalate", False) else f"id={defer_id}"
        _note_signal(src, [p], f"deferred_activated · {tag}")
    _notify_activate(
        len(pending_all),
        total_snap,
        invalid_notes,
        pending_all,
        timeout,
        rediagnose=False,
        escalate_notes=escalate_notes,
    )
    return len(pending_all)


def _flush_pending_outcomes(
    pending_outcomes: dict[str, dict],
    recorded_codes: set[str],
    *,
    status: str,
    codes: set[str] | None = None,
    detail: str = "",
) -> None:
    for code, info in pending_outcomes.items():
        if code in recorded_codes:
            continue
        if codes is not None and code not in codes:
            continue
        note = str(info.get("detail") or "")
        if detail:
            note = f"{note} · {detail}" if note else detail
        record_defer_outcome(
            status=status,
            code=code,
            name=str(info.get("name") or ""),
            plan_ref_price=float(info.get("plan_ref_price") or 0),
            current_price=float(info.get("current_price") or 0),
            priority=str(info.get("priority") or ""),
            reason=str(info.get("reason") or ""),
            detail=note,
        )
        recorded_codes.add(code)


def _stub(code: str):
    from trading.auto_sell import PendingSell

    return PendingSell(code, code, 0, 0, 0, 0, "")


def _order_codes(item: dict) -> set[str]:
    codes: set[str] = set()
    for order in item.get("orders") or []:
        if isinstance(order, dict) and order.get("code"):
            codes.add(str(order.get("code")))
    return codes


def _restore_candidates(candidates: list[tuple[dict, list]]) -> None:
    """재진단 실패 시 유예 후보를 현재 파일과 병합 복원. 실패해도 예외를 올리지 않는다."""
    codes: list[str] = []
    try:
        with _lock:
            data = _load()
            items = [i for i in (data.get("items") or []) if isinstance(i, dict)]
            existing_ids = {str(i.get("id") or "") for i in items if i.get("id")}
            existing_codes: set[str] = set()
            for item in items:
                existing_codes.update(_order_codes(item))
            for item, orders in candidates:
                if not isinstance(item, dict):
                    continue
                codes.extend(sorted(_order_codes(item)))
                item_id = str(item.get("id") or "")
                if item_id and item_id in existing_ids:
                    continue
                order_codes = _order_codes(item)
                if order_codes and order_codes.issubset(existing_codes):
                    continue
                restored = dict(item)
                if orders and not restored.get("orders"):
                    restored["orders"] = [_pending_to_dict(p) for p in orders]
                items.append(restored)
                if item_id:
                    existing_ids.add(item_id)
                existing_codes.update(order_codes)
            data["items"] = items
            _save(data)
    except Exception as exc:
        print(
            f"[deferred_sell] CRITICAL 유예 복원 실패 codes={codes}: {type(exc).__name__}: {exc}",
            flush=True,
        )


def format_activate_report(
    passed: int,
    total: int,
    invalid_notes: list[str],
    pending: list,
    timeout: int,
    *,
    rediagnose: bool,
    escalate_notes: list[str] | None = None,
) -> str:
    """유예 매도 장개시 재검증 텔레그램 본문 (이모지 없음)."""
    escalate_notes = escalate_notes or []
    esc_n = sum(1 for p in pending if getattr(p, "escalate", False)) or len(escalate_notes)
    normal_n = max(0, passed - esc_n)
    invalid_up = [n for n in invalid_notes if "회복" in n or "반등" in n or "+" in n]
    lines = [
        "====================",
        "[1] 유예 매도 장개시 재검증 결과",
        f"* 활성화: 총 {passed}건 (긴급 상향 {esc_n}건 / 일반 {normal_n}건)",
        f"* 상방 반등 무효화: {len(invalid_up)}건"
        + (
            f" (사유: {invalid_up[0]})"
            if invalid_up
            else (" (사유: 스냅샷 대비 회복)" if invalid_notes else "")
        ),
    ]
    if escalate_notes:
        head = escalate_notes[0]
        more = f" 외 {len(escalate_notes) - 1}건" if len(escalate_notes) > 1 else ""
        lines.append(f"- 긴급 상향 종목: {head} 갭하락 -> 최우선 진단{more}")
    else:
        lines.append("- 긴급 상향 종목: 없음")
    if invalid_notes and not invalid_up:
        lines.append("* 기타 무효: " + ", ".join(invalid_notes[:8]) + (" …" if len(invalid_notes) > 8 else ""))
    if pending:
        names = ", ".join(f"{p.name or p.code} {p.qty}주" for p in pending[:8])
        extra = f" 외 {len(pending) - 8}건" if len(pending) > 8 else ""
        mode = "재진단" if rediagnose else "스냅샷"
        lines += [
            f"* 승인 대기 {passed}건 ({mode} · y/n · {timeout // 60}분)",
            f"* {names}{extra}",
        ]
    else:
        lines.append("* 승인 대기 없음")
    lines += [
        "> 요약: 갭 하락 손절 누락 차단 및 장 초반 호가 보호 정합성 반영",
        "====================",
    ]
    return "\n".join(lines)


def _notify_activate(
    passed: int,
    total: int,
    invalid_notes: list[str],
    pending: list,
    timeout: int,
    *,
    rediagnose: bool,
    escalate_notes: list[str] | None = None,
) -> None:
    from telegram.tel_send import send_message

    text = format_activate_report(
        passed,
        total,
        invalid_notes,
        pending,
        timeout,
        rediagnose=rediagnose,
        escalate_notes=escalate_notes,
    )
    try:
        send_message(text)
    except Exception as exc:
        print(f"[deferred_sell] 텔레그램 안내 실패: {exc}", flush=True)


def _note_signal(source: str, orders: list, note: str) -> None:
    try:
        from trading import signal_log as sl

        src = source if source in ("watch_sell", "auto_sell") else "watch_sell"
        rows = []
        for p in orders:
            row = sl._base_row(src, p.code, getattr(p, "name", "") or p.code, getattr(p, "price", 0) or 0, getattr(p, "score", None))
            row.update(
                action=sl.ACTION_SELL,
                note=f"{note} · {getattr(p, 'sell_type', '') or ''} {getattr(p, 'qty', 0):,}주".strip(" ·"),
            )
            rows.append(row)
        sl._logged(src, sl._append(rows), "유예 매도")
    except Exception as exc:
        print(f"[deferred_sell] signal_log: {exc}", flush=True)
