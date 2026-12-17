"""Read-only loaders for dashboard APIs. Never call broker REST APIs."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_ROOT = Path(__file__).resolve().parent.parent
_DATA = _ROOT / "config" / "data"
_KST = ZoneInfo("Asia/Seoul")
_SECRET_KEYS = re.compile(
    r"(app_?key|app_?secret|token|password|secret|cano|account_number|bot_token|api_key)",
    re.I,
)


def _safe_json(path: Path, default: Any) -> tuple[Any, str | None]:
    if not path.is_file():
        return default, f"missing:{path.name}"
    try:
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            return default, f"empty:{path.name}"
        data = json.loads(raw)
        return data, None
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return default, f"corrupt:{path.name}"


def scrub_secrets(obj: Any) -> Any:
    """Recursively drop keys that look like secrets."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if _SECRET_KEYS.search(str(k)):
                continue
            out[str(k)] = scrub_secrets(v)
        return out
    if isinstance(obj, list):
        return [scrub_secrets(x) for x in obj]
    return obj


def _pct(numer: float, denom: float) -> float | None:
    if denom is None or abs(float(denom)) < 1e-12:
        return None
    try:
        return round((float(numer) / float(denom)) * 100.0, 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _holding_days(registered_at: str) -> int | None:
    try:
        raw = (registered_at or "")[:19]
        if not raw:
            return None
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(raw, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
        return max(0, (datetime.now() - dt).days)
    except Exception:
        return None


def _resolve_display_name(code: object, name: object, name_map: dict[str, str]) -> str:
    """대시보드 표시용 종목명만 — 코드는 반환하지 않음."""
    nm = str(name or "").strip()
    if nm:
        return nm
    c = str(code or "").strip().zfill(6)
    if len(c) == 6 and c.isdigit():
        return name_map.get(c, "")
    return ""


def load_positions() -> dict:
    warnings: list[str] = []
    positions: list[dict] = []
    try:
        from utils.dashboard_events import local_code_name_map

        name_map = local_code_name_map()
    except Exception:
        name_map = {}

    auto, w = _safe_json(_DATA / "auto_stops.json", {"items": []})
    if w:
        warnings.append(w)
    items = auto.get("items", []) if isinstance(auto, dict) else []
    for raw in items if isinstance(items, list) else []:
        if not isinstance(raw, dict):
            continue
        try:
            entry = float(raw.get("entry_price") or 0)
            stop = float(raw.get("stop_price") or 0)
            hard = float(raw.get("hard_floor") or 0)
            tp1 = float(raw.get("tp1") or 0)
            tp2 = float(raw.get("tp2") or 0)
            high = float(raw.get("high_water") or 0)
            last = high if high > 0 else entry
            pnl = _pct(last - entry, entry)
            positions.append(
                {
                    "source": "auto_stop",
                    "name": _resolve_display_name(raw.get("stk_cd"), raw.get("stk_nm"), name_map),
                    "qty": int(raw.get("qty") or 0),
                    "status": str(raw.get("status") or ""),
                    "entry_price": int(entry) if entry else 0,
                    "last_price": int(last) if last else 0,
                    "pnl_pct": pnl,
                    "hard_stop": int(hard) if hard else 0,
                    "stop_price": int(stop) if stop else 0,
                    "tp1": int(tp1) if tp1 else 0,
                    "tp2": int(tp2) if tp2 else 0,
                    "trail_floor": int(stop) if stop else 0,
                    "atr_pct": float(raw.get("atr_pct") or 0),
                    "stage": int(raw.get("stage") or 0),
                    "holding_days": _holding_days(str(raw.get("registered_at") or "")),
                    "registered_at": str(raw.get("registered_at") or "")[:32],
                }
            )
        except (TypeError, ValueError):
            continue

    deferred, w = _safe_json(_DATA / "deferred_sells.json", {"items": []})
    if w:
        warnings.append(w)
    for batch in (deferred.get("items", []) if isinstance(deferred, dict) else []) or []:
        if not isinstance(batch, dict):
            continue
        for order in batch.get("orders") or []:
            if not isinstance(order, dict):
                continue
            try:
                avg = float(order.get("avg_price") or order.get("price") or 0)
                positions.append(
                    {
                        "source": "deferred_sell",
                        "name": _resolve_display_name(order.get("code"), order.get("name"), name_map),
                        "qty": int(order.get("qty") or 0),
                        "status": "deferred",
                        "entry_price": int(avg) if avg else 0,
                        "last_price": int(float(order.get("price") or avg) or 0),
                        "pnl_pct": None,
                        "hard_stop": 0,
                        "stop_price": 0,
                        "tp1": 0,
                        "tp2": 0,
                        "trail_floor": 0,
                        "atr_pct": 0.0,
                        "stage": 0,
                        "holding_days": None,
                        "registered_at": str(batch.get("created_at") or "")[:32],
                    }
                )
            except (TypeError, ValueError):
                continue

    external, w = _safe_json(_DATA / "external_accounts.json", {"accounts": {}})
    if w:
        warnings.append(w)
    accounts = external.get("accounts", {}) if isinstance(external, dict) else {}
    if isinstance(accounts, dict):
        for acct_name, acct in accounts.items():
            if not isinstance(acct, dict):
                continue
            for h in acct.get("holdings") or []:
                if not isinstance(h, dict):
                    continue
                try:
                    avg = float(h.get("avg_price") or 0)
                    positions.append(
                        {
                            "source": f"external:{acct_name}",
                            "name": _resolve_display_name(h.get("code"), h.get("name"), name_map),
                            "qty": int(h.get("qty") or 0),
                            "status": "external",
                            "entry_price": int(avg) if avg else 0,
                            "last_price": int(avg) if avg else 0,
                            "pnl_pct": None,
                            "hard_stop": 0,
                            "stop_price": 0,
                            "tp1": 0,
                            "tp2": 0,
                            "trail_floor": 0,
                            "atr_pct": 0.0,
                            "stage": 0,
                            "holding_days": _holding_days(str(h.get("opened_at") or "")),
                            "registered_at": str(h.get("opened_at") or "")[:32],
                        }
                    )
                except (TypeError, ValueError):
                    continue

    gap, w = _safe_json(_DATA / "pending_gap_queue.json", {"items": []})
    if w:
        warnings.append(w)
    gap_count = 0
    if isinstance(gap, dict):
        items = gap.get("items") or []
        if isinstance(items, list):
            gap_count = sum(1 for x in items if isinstance(x, dict) and x.get("status") == "waiting")

    return {
        "positions": scrub_secrets(positions),
        "active_stop_count": sum(1 for p in positions if p.get("source") == "auto_stop"),
        "gap_waiting": gap_count,
        "data_warning": "; ".join(warnings) if warnings else "",
        "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
    }


def _meminfo() -> dict:
    out = {"mem_total_mb": 0, "mem_available_mb": 0, "swap_total_mb": 0, "swap_free_mb": 0}
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return out
    vals: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith(":"):
            try:
                vals[parts[0][:-1]] = int(parts[1])
            except ValueError:
                pass
    out["mem_total_mb"] = round(vals.get("MemTotal", 0) / 1024)
    out["mem_available_mb"] = round(vals.get("MemAvailable", 0) / 1024)
    out["swap_total_mb"] = round(vals.get("SwapTotal", 0) / 1024)
    out["swap_free_mb"] = round(vals.get("SwapFree", 0) / 1024)
    return out


def _systemctl_status(unit: str) -> dict:
    result = {"unit": unit, "active": "unknown", "uptime_sec": None, "detail": ""}
    try:
        active = subprocess.run(
            ["systemctl", "is-active", unit],
            capture_output=True,
            text=True,
            timeout=2,
        )
        result["active"] = (active.stdout or active.stderr or "unknown").strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        result["active"] = "unavailable"
    try:
        show = subprocess.run(
            ["systemctl", "show", unit, "-p", "ActiveEnterTimestamp", "-p", "SubState", "--value"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        lines = [ln.strip() for ln in (show.stdout or "").splitlines() if ln.strip()]
        if lines:
            result["detail"] = " · ".join(lines[:3])
    except (OSError, subprocess.SubprocessError):
        pass
    return result


def _count_today_events() -> dict:
    from utils.dashboard_events import load_dashboard_events

    today = datetime.now(_KST).strftime("%Y-%m-%d")
    events = load_dashboard_events(limit=500)
    buys = sells = guards = 0
    latest_briefing = ""
    for ev in events:
        ts = str(ev.get("ts") or "")
        if not ts.startswith(today):
            continue
        cat = ev.get("category")
        title = str(ev.get("title") or "")
        body = str(ev.get("body") or "")
        if cat == "BUY":
            buys += 1
        elif cat in ("SELL", "STOP"):
            sells += 1
        blob = f"{title}\n{body}".lower()
        if "guard" in blob or "스킵" in blob or "차단" in blob or "halt" in blob:
            guards += 1
        if cat == "BRIEFING" and not latest_briefing:
            latest_briefing = title or body.splitlines()[0][:80]
    return {
        "buys_today": buys,
        "sells_today": sells,
        "guard_blocks_today": guards,
        "latest_briefing": latest_briefing,
    }


def load_overview() -> dict:
    warnings: list[str] = []
    bot = _systemctl_status("ai-stock")
    dash = _systemctl_status("ai-stock-dashboard")
    mem = _meminfo()
    pos = load_positions()
    if pos.get("data_warning"):
        warnings.append(str(pos["data_warning"]))
    counts = _count_today_events()
    heartbeat = ""
    try:
        from utils.dashboard_events import event_file_mtime

        mtime = event_file_mtime()
        if mtime:
            heartbeat = datetime.fromtimestamp(mtime, tz=_KST).isoformat(timespec="seconds")
    except Exception:
        pass
    return scrub_secrets(
        {
            "bot": bot,
            "dashboard_service": dash,
            "memory": mem,
            "active_stop_count": pos.get("active_stop_count", 0),
            "gap_waiting": pos.get("gap_waiting", 0),
            "last_heartbeat": heartbeat,
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
            "data_warning": "; ".join(warnings) if warnings else "",
            **counts,
        }
    )


def load_analytics(*, days: int = 30) -> dict:
    warnings: list[str] = []
    daily: list[dict] = []
    win_rate = None
    payoff = None
    profit_factor = None
    total_pnl = None
    n_trips = 0
    guard_reasons: list[dict] = []
    try:
        from trading.trade_review import review_trades, trip_stats

        review = review_trades(days=max(1, min(days, 90)))
        trips = getattr(review, "trips", None) or []
        stats = trip_stats(trips)
        n_trips = int(getattr(stats, "n", 0) or 0)
        win_rate = getattr(stats, "win_rate", None)
        payoff = getattr(stats, "payoff", None)
        profit_factor = getattr(stats, "profit_factor", None)
        total_pnl = getattr(stats, "total_pnl", None)
        by_day: dict[str, float] = {}
        for t in trips:
            try:
                exit_t = getattr(t, "exit_time", None) or getattr(t, "exit_at", None)
                if isinstance(exit_t, datetime):
                    key = exit_t.strftime("%Y-%m-%d")
                else:
                    key = str(exit_t)[:10]
                pnl = float(getattr(t, "pnl", 0) or 0)
                by_day[key] = by_day.get(key, 0.0) + pnl
            except (TypeError, ValueError):
                continue
        cum = 0.0
        for day in sorted(by_day):
            cum += by_day[day]
            daily.append({"date": day, "pnl": round(by_day[day], 0), "cum_pnl": round(cum, 0)})
        # exit category as proxy for guard/skip-ish reasons when available
        reason_counts: dict[str, int] = {}
        for t in trips:
            cat = str(getattr(t, "exit_category", "") or getattr(t, "exit_reason", "") or "기타")
            reason_counts[cat] = reason_counts.get(cat, 0) + 1
        guard_reasons = [
            {"reason": k, "count": v}
            for k, v in sorted(reason_counts.items(), key=lambda x: -x[1])[:12]
        ]
    except Exception as exc:
        warnings.append(f"analytics:{type(exc).__name__}")

    # Supplement guard skips from recent dashboard events
    try:
        from utils.dashboard_events import load_dashboard_events

        skip_counts: dict[str, int] = {}
        for ev in load_dashboard_events(limit=300):
            body = str(ev.get("body") or "")
            title = str(ev.get("title") or "")
            blob = f"{title}\n{body}"
            if "스킵" in blob or "차단" in blob or "HALT" in blob or "보류" in blob:
                key = title[:60] or "스킵/차단"
                skip_counts[key] = skip_counts.get(key, 0) + 1
        for k, v in sorted(skip_counts.items(), key=lambda x: -x[1])[:8]:
            guard_reasons.append({"reason": k, "count": v})
    except Exception:
        pass

    return scrub_secrets(
        {
            "days": days,
            "n_trips": n_trips,
            "win_rate": win_rate,
            "payoff": payoff,
            "profit_factor": profit_factor,
            "total_pnl": total_pnl,
            "daily_pnl": daily,
            "guard_reasons": guard_reasons[:15],
            "data_warning": "; ".join(warnings) if warnings else "",
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
        }
    )


def _slim_review_row(row: dict, *, keep: tuple[str, ...]) -> dict:
    """대시보드용 — 종목코드·시크릿 제외, 표시 필드만."""
    out: dict[str, Any] = {}
    for key in keep:
        if key in row and key not in ("code", "stk_cd", "ticker"):
            out[key] = row.get(key)
    # 종목명은 name 우선
    name = row.get("name") or row.get("stk_nm") or ""
    if name:
        out["name"] = str(name)
    return out


def load_trade_review(*, days: int = 7) -> dict:
    """매수 추격·매도 재주문·유예매도 복기 스냅샷 (웹 대시보드용)."""
    days = max(1, min(int(days or 7), 30))
    warnings: list[str] = []
    buy: dict[str, Any] = {}
    sell: dict[str, Any] = {}
    deferred: dict[str, Any] = {}
    lines: list[str] = []

    try:
        from trading.trade_review import (
            format_deferred_sell_review_block,
            format_followup_review_block,
            summarize_buy_followup_outcomes,
            summarize_deferred_sell_outcomes,
            summarize_sell_followup_outcomes,
        )

        buy_raw = summarize_buy_followup_outcomes(days=days)
        sell_raw = summarize_sell_followup_outcomes(days=days)
        deferred_raw = summarize_deferred_sell_outcomes(days=days)

        buy_keep = (
            "at",
            "date",
            "status",
            "action",
            "name",
            "chase_pct",
            "effective_rr",
            "detail",
            "blocked_notional",
        )
        sell_keep = ("at", "date", "status", "action", "name", "qty", "steps", "detail")
        defer_keep = (
            "at",
            "date",
            "status",
            "name",
            "close_vs_plan_pct",
            "plan_ref_price",
            "close_price",
            "detail",
        )

        def _pack(summary: dict, keep: tuple[str, ...], limit: int = 25) -> dict:
            records = [
                _slim_review_row(r, keep=keep)
                for r in (summary.get("records") or [])
                if isinstance(r, dict)
            ]
            out = {k: v for k, v in summary.items() if k != "records"}
            out["records"] = list(reversed(records[-limit:]))
            return out

        buy = _pack(buy_raw, buy_keep)
        sell = _pack(sell_raw, sell_keep)
        deferred = _pack(deferred_raw, defer_keep)

        lines = format_followup_review_block(
            days=days, buy_summary=buy_raw, sell_summary=sell_raw
        ) + format_deferred_sell_review_block(deferred_raw, days=days)
    except Exception as exc:
        warnings.append(f"trade_review:{type(exc).__name__}")

    return scrub_secrets(
        {
            "days": days,
            "buy": buy,
            "sell": sell,
            "deferred": deferred,
            "summary_lines": lines,
            "data_warning": "; ".join(warnings) if warnings else "",
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
        }
    )
