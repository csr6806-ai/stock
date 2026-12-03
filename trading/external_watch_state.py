"""타사 계좌(watch real) 리스크 상태 — anal 확정 floor·액션을 persist 하고 eval 시 펄스.

자동 주문·auto_stop 편입 없음. TEMPORAL_EXIT 없음.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

from trading.position_action import (
    FULL_STOP,
    FULL_TAKE,
    MISSED_STOP_EXIT,
    ActionRules,
)

_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "external_watch_state.json"
_lock = threading.RLock()

SELL_ALERT_KINDS = frozenset({FULL_STOP, MISSED_STOP_EXIT})


def _empty() -> dict:
    return {"version": 1, "accounts": {}}


def _load() -> dict:
    if not _FILE.is_file():
        return _empty()
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    data.setdefault("accounts", {})
    return data


def _save(data: dict) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, _FILE)


def upsert_from_analysis(analysis) -> None:
    """anal 종료 시 계좌×종목 상태 저장."""
    pf = analysis.portfolio
    account = getattr(pf, "account", "") or ""
    if not account:
        return
    now = datetime.now().isoformat(timespec="seconds")
    rows: dict[str, dict] = {}
    for r in analysis.rows:
        p = r.position
        code = p.holding.code
        g = r.missed_guide
        rows[code] = {
            "name": p.holding.name or code,
            "action": r.action.kind,
            "action_label": r.action.label,
            "pnl_pct": round(p.return_pct, 2),
            "weight": round(r.weight_pct, 2),
            "score": r.total_score,
            "price": int(p.price),
            "final_floor": int(g.final_floor_price) if g else 0,
            "rebound": int(g.rebound_target_price) if g else 0,
            "as_of": now,
        }
    with _lock:
        data = _load()
        data["accounts"][account] = {"updated_at": now, "items": rows}
        _save(data)


def get_account_state(account: str) -> dict[str, dict]:
    with _lock:
        block = (_load().get("accounts") or {}).get(account) or {}
        items = block.get("items") or {}
        return dict(items) if isinstance(items, dict) else {}


def diff_risk_alerts(
    account: str,
    *,
    positions: list,
    weight_fn,
    action_by_code: dict[str, object] | None = None,
    rules: ActionRules | None = None,
) -> list[str]:
    """시세 스냅샷 기준 변경분 알림 문구. positions: PositionEval 목록."""
    rules = rules or ActionRules.from_settings()
    prev = get_account_state(account)
    alerts: list[str] = []
    seen: set[str] = set()

    for p in positions:
        if not getattr(p, "ok", False):
            continue
        code = p.holding.code
        seen.add(code)
        name = p.holding.name or code
        ret = float(p.return_pct)
        price = int(p.price)
        old = prev.get(code) or {}
        old_action = str(old.get("action") or "")
        floor = int(old.get("final_floor") or 0)

        # 익절선 최초 돌파
        if ret >= rules.take_profit_pct and old_action != FULL_TAKE:
            if not old or float(old.get("pnl_pct") or -999) < rules.take_profit_pct:
                alerts.append(f"[익절선] {name}({code}) {ret:+.1f}% ≥ +{rules.take_profit_pct:g}%")

        # 골든타임 신규 진입
        in_golden = rules.missed_stop_pct < ret <= rules.hard_stop_pct
        was_golden = False
        if old:
            op = float(old.get("pnl_pct") or 0)
            was_golden = rules.missed_stop_pct < op <= rules.hard_stop_pct
        if in_golden and not was_golden:
            alerts.append(f"[골든타임] {name}({code}) {ret:+.1f}% (손절 {rules.hard_stop_pct:g}% 이내)")

        # 액션 악화 (보유→전량손절 등)
        act = action_by_code.get(code) if action_by_code else None
        kind = getattr(act, "kind", None) if act is not None else None
        if kind in SELL_ALERT_KINDS and old_action not in SELL_ALERT_KINDS:
            label = getattr(act, "label", kind)
            alerts.append(f"[액션악화] {name}({code}) → {label} ({ret:+.1f}%)")

        # 직전 anal 확정 방어선 이탈
        if floor > 0 and price > 0 and price < floor:
            prev_below = bool(old.get("below_floor"))
            if not prev_below:
                alerts.append(f"[방어선] {name}({code}) {price:,}원 < floor {floor:,}원")

    # 상태 파일의 below_floor 플래그는 upsert_from_analysis 가 아닌 eval pulse 에서 갱신하지 않음
    # (anal 확정값만 floor 소스). 펄스만 보낸다.
    return alerts[:8]


def mark_floor_breaches(account: str, positions: list) -> None:
    """eval 후 floor 이탈 여부를 state 에 표시해 중복 알림을 줄인다."""
    prev = get_account_state(account)
    if not prev:
        return
    now = datetime.now().isoformat(timespec="seconds")
    changed = False
    by_code = {p.holding.code: p for p in positions if getattr(p, "ok", False)}
    for code, old in prev.items():
        floor = int(old.get("final_floor") or 0)
        p = by_code.get(code)
        below = bool(p and floor > 0 and int(p.price) < floor)
        if bool(old.get("below_floor")) != below:
            old["below_floor"] = below
            old["as_of"] = now
            changed = True
    if not changed:
        return
    with _lock:
        data = _load()
        block = data.setdefault("accounts", {}).setdefault(account, {})
        block["items"] = prev
        block["updated_at"] = now
        _save(data)


def format_pulse(account: str, alerts: list[str]) -> str:
    if not alerts:
        return ""
    lines = [f"[{account}] 리스크 펄스 {len(alerts)}건", *[f"* {a}" for a in alerts]]
    return "\n".join(lines)
