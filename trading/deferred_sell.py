"""장외 watch/auto sell 진단 → 장 개시 후 승인 대기 유예(Defer).

장 개시 시 잔고·수량 재검증 후, 기본(defer_rediagnose)으로는 유예 종목만 재진단해
어제 스냅샷 판정이 갭·반전으로 무효화되면 폐기한다. 통과분만 pending.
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
    if snap_price <= 0 or live_price <= 0:
        return 0.0
    return abs(live_price - snap_price) / snap_price * 100.0


def activate_deferred_sells(host: str) -> int:
    """장 개시 후 유예건 재검증(±재진단) → pending 등록. 활성화한 주문 건수 반환."""
    from telegram.tel_send import send_message
    from trading.auto_sell import AutoSellError, clear_pending, fetch_holdings, has_pending, set_pending
    from utils.stock_blacklist import trade_block_reason

    cfg = get_auto_sell_settings()
    timeout = int(cfg.get("confirm_timeout_sec", 300))
    rediagnose = bool(cfg.get("defer_rediagnose", True))
    invalidate_pct = float(cfg.get("defer_invalidate_pct", 3.0))
    now = datetime.now()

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

    snap_orders: list = []
    invalid_notes: list[str] = []
    total_snap = 0
    for item, orders in candidates:
        defer_id = str(item.get("id") or "")
        for p in orders:
            total_snap += 1
            held = holdings.get(p.code)
            if held is None or held.qty <= 0:
                invalid_notes.append(f"{p.code} 미보유")
                _note_signal(str(item.get("source") or "watch_sell"), [p], "deferred_invalidated · 미보유")
                continue
            blocked = trade_block_reason(p.code)
            if blocked:
                invalid_notes.append(f"{p.code} {blocked}")
                _note_signal(str(item.get("source") or "watch_sell"), [p], f"deferred_invalidated · {blocked}")
                continue
            live = int(held.price or 0)
            drift = _price_drift_pct(int(p.price or 0), live)
            if invalidate_pct > 0 and drift >= invalidate_pct:
                reason = f"가격 드리프트 {drift:.1f}%≥{invalidate_pct:g}%"
                invalid_notes.append(f"{p.code} {reason}")
                _note_signal(
                    str(item.get("source") or "watch_sell"),
                    [p],
                    f"deferred_invalidated · {reason}",
                )
                print(f"[deferred_sell] 스킵 {p.code}: {reason}", flush=True)
                continue
            qty = min(int(p.qty), int(held.qty))
            if qty < 1:
                continue
            p.qty = qty
            p.held_qty = held.qty
            p.avg_price = held.avg_price
            p.price = live or p.price
            snap_orders.append((str(item.get("source") or "watch_sell"), defer_id, p))

    # 후보 파일에서 제거 (이후 실패해도 재진단 경로가 다시 쌓을 수 있음 — 잔고 실패는 위에서 return)
    with _lock:
        data = _load()
        done_ids = {str(item.get("id") or "") for item, _ in candidates}
        data["items"] = [i for i in (data.get("items") or []) if str(i.get("id") or "") not in done_ids]
        _save(data)

    if not snap_orders:
        try:
            send_message(
                f"유예 매도 활성화: 유효 0건 (스냅샷 {total_snap}건)\n"
                + ("* 무효: " + ", ".join(invalid_notes[:12]) if invalid_notes else "* 사유: 미보유·TTL 등")
            )
        except Exception:
            pass
        return 0

    if rediagnose:
        codes = {p.code for _, _, p in snap_orders}
        from trading import auto_sell

        try:
            result = auto_sell.run_diagnosis(host, None, codes=codes)
        except AutoSellError as exc:
            # 재진단 실패 시 스냅샷을 파일에 되돌림
            _restore_candidates(candidates)
            print(f"[deferred_sell] 재진단 실패 — 유예 유지: {exc}", flush=True)
            try:
                send_message(f"유예 매도 재진단 실패 — 유예 유지: {exc}")
            except Exception:
                pass
            return 0

        pending = [p for p in result.pending if p.code in codes]
        dropped = codes - {p.code for p in pending}
        for code in sorted(dropped):
            invalid_notes.append(f"{code} 재진단 철회")
            _note_signal("watch_sell", [_stub(code)], "deferred_invalidated · 재진단 철회")

        # run_diagnosis 가 넣은 pending 을 스냅샷 코드만으로 다시 맞춤
        clear_pending()
        if pending:
            set_pending(pending, result.timeout_sec or timeout)
            for p in pending:
                _note_signal("watch_sell", [p], "deferred_activated · 재진단")

        _notify_activate(len(pending), total_snap, invalid_notes, pending, result.timeout_sec or timeout, rediagnose=True)
        return len(pending)

    # 재진단 OFF: 기존처럼 스냅샷 수량만으로 pending
    pending_all = [p for _, _, p in snap_orders]
    clear_pending()
    set_pending(pending_all, timeout)
    for src, defer_id, p in snap_orders:
        _note_signal(src, [p], f"deferred_activated id={defer_id}")
    _notify_activate(len(pending_all), total_snap, invalid_notes, pending_all, timeout, rediagnose=False)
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


def _notify_activate(
    passed: int,
    total: int,
    invalid_notes: list[str],
    pending: list,
    timeout: int,
    *,
    rediagnose: bool,
) -> None:
    from telegram.tel_send import send_message

    invalid_n = len(invalid_notes)
    mode = "재진단" if rediagnose else "스냅샷"
    names = ", ".join(f"{p.name or p.code} {p.qty}주" for p in pending[:8])
    extra = f" 외 {len(pending) - 8}건" if len(pending) > 8 else ""
    lines = [
        f"유예된 watch sell {total}건 중 {passed}건 {mode} 통과 · {invalid_n}건 무효",
    ]
    if invalid_notes:
        lines.append("* 무효: " + ", ".join(invalid_notes[:10]) + (" …" if len(invalid_notes) > 10 else ""))
    if pending:
        lines += [
            f"* 승인 대기 {passed}건 (y/n)",
            f"* {names}{extra}",
            f"* {timeout // 60}분 안에 y 승인 · n 취소",
        ]
    else:
        lines.append("* 승인 대기 없음")
    try:
        send_message("\n".join(lines))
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
