"""장외 watch/auto sell 진단 → 장 개시 후 승인 대기 유예(Defer).

장 개시 시 잔고·수량 재검증 후, 방향성 비대칭 드리프트로 급락은 긴급 상향(escalate),
위험 트랙 상방 반등은 무효화, 익절 트랙 상방은 재진단한다.
open_guard_until 중에는 하한선 긴급건만 즉시 처리하고 나머지는 파일에 유지한다.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from utils.settings import get_auto_sell_settings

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
    entry = {
        "id": defer_id,
        "created_at": now.isoformat(timespec="seconds"),
        "expires_at": (now + timedelta(hours=ttl)).isoformat(timespec="seconds"),
        "source": source,
        "group": group,
        "codes": list(codes or []),
        "market_closed": True,
        "closed_reason": closed_reason,
        "orders": [_pending_to_dict(p) for p in pending],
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


def _classify_defer_drift(order, live_price: int, cfg: dict | None = None) -> tuple[str, str]:
    """방향성·트랙 기반 판정 → (keep|escalate|invalidate, 사유)."""
    cfg = cfg or get_auto_sell_settings()
    snap = int(getattr(order, "price", 0) or 0)
    live = int(live_price or 0)
    signed = _signed_drift_pct(snap, live)
    try:
        down = float(cfg.get("defer_down_escalate_pct", -2.0))
    except (TypeError, ValueError):
        down = -2.0
    try:
        up = float(
            cfg.get(
                "defer_up_invalidate_pct",
                cfg.get("defer_invalidate_pct", 3.0),
            )
        )
    except (TypeError, ValueError):
        up = 3.0

    if signed <= down:
        return "escalate", f"갭하락 {signed:+.2f}%≤{down:g}% → 긴급 상향"

    if signed >= up:
        if _is_profit_track(order):
            # 익절 트랙 상방: 무효화하지 않고 재진단/유지
            return "keep", f"익절 갭상승 {signed:+.2f}%≥+{up:g}% → 재진단"
        avg = int(getattr(order, "avg_price", 0) or 0)
        # 위험/손절 트랙이 본절·수익권으로 반등하면 무효화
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
            action, detail = _classify_defer_drift(p, live, cfg)
            signed = _signed_drift_pct(int(p.price or 0), live)
            if action == "invalidate":
                invalid_notes.append(f"{p.code} {detail}")
                _note_signal(src, [p], f"deferred_invalidated · {detail}")
                print(f"[deferred_sell] 스킵 {p.code}: {detail}", flush=True)
                continue
            qty = min(int(p.qty), int(held.qty))
            if qty < 1:
                continue
            p.qty = qty
            p.held_qty = held.qty
            p.avg_price = held.avg_price
            p.price = live or p.price
            if action == "escalate":
                p.escalate = True
                escalate_notes.append(f"{p.name or p.code}({p.code}) {signed:+.2f}%")
                _note_signal(src, [p], f"deferred_escalate · {detail}")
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
            print(f"[deferred_sell] 재진단 실패 — 유예 유지: {exc}", flush=True)
            try:
                send_message(f"유예 매도 재진단 실패 — 유예 유지: {exc}")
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


def _stub(code: str):
    from trading.auto_sell import PendingSell

    return PendingSell(code, code, 0, 0, 0, 0, "")


def _restore_candidates(candidates: list[tuple[dict, list]]) -> None:
    with _lock:
        data = _load()
        for item, _ in candidates:
            data["items"].append(item)
        _save(data)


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
