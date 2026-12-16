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


def _risk_fields(*, entry: float, hard: float, tp1: float, mark: float) -> dict:
    """Distance-to-hard / TP1 using mark (high-water or entry — not live LTP)."""
    to_hard = _pct(mark - hard, entry) if hard > 0 and entry > 0 else None
    to_tp1 = _pct(tp1 - mark, entry) if tp1 > 0 and entry > 0 else None
    level = "none"
    if to_hard is not None:
        if to_hard <= 1.0:
            level = "critical"
        elif to_hard <= 3.0:
            level = "warn"
        else:
            level = "ok"
    return {
        "mark_price": int(mark) if mark else 0,
        "mark_basis": "high_water_or_entry",
        "dist_to_hard_pct": to_hard,
        "dist_to_tp1_pct": to_tp1,
        "risk_level": level,
    }


def load_positions() -> dict:
    warnings: list[str] = []
    positions: list[dict] = []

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
            row = {
                "source": "auto_stop",
                "code": str(raw.get("stk_cd") or ""),
                "name": str(raw.get("stk_nm") or ""),
                "qty": int(raw.get("qty") or 0),
                "status": str(raw.get("status") or ""),
                "entry_price": int(entry) if entry else 0,
                "last_price": int(last) if last else 0,
                "high_water": int(high) if high else 0,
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
            row.update(_risk_fields(entry=entry, hard=hard, tp1=tp1, mark=last))
            positions.append(row)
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
                        "code": str(order.get("code") or ""),
                        "name": str(order.get("name") or ""),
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
                            "code": str(h.get("code") or ""),
                            "name": str(h.get("name") or ""),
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

    # Riskier auto_stops first
    def _sort_key(p: dict) -> tuple:
        order = {"critical": 0, "warn": 1, "ok": 2, "none": 3}
        return (0 if p.get("source") == "auto_stop" else 1, order.get(str(p.get("risk_level")), 9))

    positions.sort(key=_sort_key)
    deferred_count = sum(1 for p in positions if p.get("source") == "deferred_sell")
    external_count = sum(1 for p in positions if str(p.get("source") or "").startswith("external"))
    return {
        "positions": scrub_secrets(positions),
        "active_stop_count": sum(1 for p in positions if p.get("source") == "auto_stop"),
        "deferred_count": deferred_count,
        "external_count": external_count,
        "risk_critical": sum(1 for p in positions if p.get("risk_level") == "critical"),
        "risk_warn": sum(1 for p in positions if p.get("risk_level") == "warn"),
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
    autodeploy_timer = _systemctl_status("ai-stock-autodeploy.timer")
    autodeploy_service = _systemctl_status("ai-stock-autodeploy.service")
    mem = _meminfo()
    pos = load_positions()
    if pos.get("data_warning"):
        warnings.append(str(pos["data_warning"]))
    counts = _count_today_events()
    heartbeat = ""
    last_deploy_ts = ""
    last_deploy_age_sec: int | None = None
    last_deploy_category = ""
    try:
        from utils.dashboard_events import event_file_mtime, load_dashboard_events

        mtime = event_file_mtime()
        if mtime:
            heartbeat = datetime.fromtimestamp(mtime, tz=_KST).isoformat(timespec="seconds")
        now = datetime.now(_KST)
        for ev in load_dashboard_events(limit=80):
            cat = str(ev.get("category") or "")
            if cat not in ("DEPLOY", "ERROR"):
                continue
            if cat == "ERROR":
                title = str(ev.get("title") or "")
                if "배포" not in title and "deploy" not in title.lower() and "롤백" not in title:
                    continue
            last_deploy_ts = str(ev.get("ts") or "")
            last_deploy_category = cat
            try:
                raw = last_deploy_ts[:19]
                dt = datetime.fromisoformat(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=_KST)
                last_deploy_age_sec = max(0, int((now - dt).total_seconds()))
            except ValueError:
                last_deploy_age_sec = None
            break
    except Exception:
        pass
    return scrub_secrets(
        {
            "bot": bot,
            "dashboard_service": dash,
            "autodeploy_timer": autodeploy_timer,
            "autodeploy_service": autodeploy_service,
            "memory": mem,
            "active_stop_count": pos.get("active_stop_count", 0),
            "deferred_count": pos.get("deferred_count", 0),
            "external_count": pos.get("external_count", 0),
            "gap_waiting": pos.get("gap_waiting", 0),
            "risk_critical": pos.get("risk_critical", 0),
            "risk_warn": pos.get("risk_warn", 0),
            "last_heartbeat": heartbeat,
            "last_deploy_ts": last_deploy_ts,
            "last_deploy_age_sec": last_deploy_age_sec,
            "last_deploy_category": last_deploy_category,
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
            "data_warning": "; ".join(warnings) if warnings else "",
            **counts,
        }
    )


def load_schedule() -> dict:
    """Next scheduled jobs from settings + last-run hints from events. No secrets/budget."""
    warnings: list[str] = []
    jobs: list[dict] = []
    try:
        from utils.settings import (
            get_auto_buy_schedule,
            get_daily_briefing,
            get_market_hours,
            get_nextday_pick,
        )

        briefing = get_daily_briefing()
        jobs.append(
            {
                "id": "daily_briefing",
                "label": "일일 브리핑",
                "enabled": bool(briefing.get("enabled")),
                "times": [str(briefing.get("time") or "")],
                "weekends": bool(briefing.get("weekends")),
            }
        )
        pick = get_nextday_pick()
        times = []
        if pick.get("enabled"):
            times.append(str(pick.get("time") or ""))
        if pick.get("morning_enabled"):
            times.append(str(pick.get("morning_time") or ""))
        jobs.append(
            {
                "id": "nextday_pick",
                "label": "매수 후보(장전/장후)",
                "enabled": bool(pick.get("enabled") or pick.get("morning_enabled")),
                "times": [t for t in times if t],
                "weekends": False,
            }
        )
        sched = get_auto_buy_schedule()
        jobs.append(
            {
                "id": "auto_buy_schedule",
                "label": "정기 자동매수",
                "enabled": bool(sched.get("enabled")),
                "times": list(sched.get("schedule") or [])[:12],
                "weekends": False,
            }
        )
        try:
            start, end = get_market_hours()
        except Exception:
            start, end = "09:00", "15:30"
        jobs.append(
            {
                "id": "market_hours",
                "label": "장 시간",
                "enabled": True,
                "times": [f"{start}-{end}"],
                "weekends": False,
            }
        )
    except Exception as exc:
        warnings.append(f"schedule:{type(exc).__name__}")

    last_runs: dict[str, str] = {}
    try:
        from utils.dashboard_events import load_dashboard_events

        for ev in load_dashboard_events(limit=200):
            cat = str(ev.get("category") or "")
            ts = str(ev.get("ts") or "")
            if cat == "BRIEFING" and "daily_briefing" not in last_runs:
                last_runs["daily_briefing"] = ts
            elif cat == "SCHEDULE" and "nextday_pick" not in last_runs:
                last_runs["nextday_pick"] = ts
            elif cat == "BUY" and "auto_buy_schedule" not in last_runs:
                last_runs["auto_buy_schedule"] = ts
            elif cat == "DEPLOY" and "deploy" not in last_runs:
                last_runs["deploy"] = ts
    except Exception:
        pass

    for job in jobs:
        job["last_run"] = last_runs.get(str(job.get("id")), "")

    deploys: list[dict] = []
    try:
        from utils.dashboard_events import load_dashboard_events

        hash_re = re.compile(r"\b([0-9a-f]{7,10})\b", re.I)
        for ev in load_dashboard_events(category="DEPLOY", limit=30):
            blob = f"{ev.get('title','')}\n{ev.get('body','')}"
            m = hash_re.search(blob)
            if ev.get("category") not in ("DEPLOY", "ERROR"):
                continue
            deploys.append(
                {
                    "ts": ev.get("ts"),
                    "category": ev.get("category"),
                    "title": ev.get("title"),
                    "short_hash": m.group(1) if m else "",
                }
            )
            if len(deploys) >= 12:
                break
        # also pull ERROR with deploy wording
        if len(deploys) < 12:
            for ev in load_dashboard_events(category="ERROR", limit=20):
                title = str(ev.get("title") or "")
                if "배포" not in title and "deploy" not in title.lower() and "롤백" not in title:
                    continue
                blob = f"{title}\n{ev.get('body','')}"
                m = hash_re.search(blob)
                deploys.append(
                    {
                        "ts": ev.get("ts"),
                        "category": "ERROR",
                        "title": title,
                        "short_hash": m.group(1) if m else "",
                    }
                )
                if len(deploys) >= 12:
                    break
    except Exception:
        pass

    return scrub_secrets(
        {
            "jobs": jobs,
            "deploys": deploys,
            "data_warning": "; ".join(warnings) if warnings else "",
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
        }
    )


def _max_drawdown_from_cum(daily: list[dict]) -> float | None:
    """Max drawdown of cumulative PnL curve as % of peak absolute scale; None if empty."""
    if not daily:
        return None
    peak = None
    max_dd = 0.0
    for row in daily:
        try:
            cum = float(row.get("cum_pnl") or 0)
        except (TypeError, ValueError):
            continue
        if peak is None or cum > peak:
            peak = cum
        if peak is None:
            continue
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
    if peak is None:
        return None
    # absolute currency drawdown; also expose pct of peak if peak > 0
    return round(max_dd, 0)


def _max_drawdown_pct(daily: list[dict]) -> float | None:
    if not daily:
        return None
    peak = None
    max_dd_pct = 0.0
    for row in daily:
        try:
            cum = float(row.get("cum_pnl") or 0)
        except (TypeError, ValueError):
            continue
        if peak is None or cum > peak:
            peak = cum
        if peak is None or abs(peak) < 1e-9:
            continue
        dd_pct = ((peak - cum) / abs(peak)) * 100.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
    return round(max_dd_pct, 2) if peak is not None else None


def _streaks_from_trips(trips: list) -> tuple[int, int]:
    """Current win streak / loss streak from newest trip backwards (by exit time)."""
    if not trips:
        return 0, 0
    ordered = list(trips)

    def _exit_key(t) -> str:
        exit_t = getattr(t, "exit_time", None) or getattr(t, "exit_at", None)
        if isinstance(exit_t, datetime):
            return exit_t.isoformat()
        return str(exit_t or "")

    ordered.sort(key=_exit_key)
    win_streak = loss_streak = 0
    # current streak from the end
    for t in reversed(ordered):
        try:
            pnl = float(getattr(t, "pnl", 0) or 0)
        except (TypeError, ValueError):
            break
        if pnl > 0:
            if loss_streak:
                break
            win_streak += 1
        elif pnl < 0:
            if win_streak:
                break
            loss_streak += 1
        else:
            break
    return win_streak, loss_streak


def load_analytics(*, days: int = 30) -> dict:
    warnings: list[str] = []
    daily: list[dict] = []
    win_rate = None
    payoff = None
    profit_factor = None
    total_pnl = None
    expectancy = None
    n_trips = 0
    exit_reasons: list[dict] = []
    by_strategy: list[dict] = []
    guard_skips: list[dict] = []
    max_drawdown = None
    max_drawdown_pct = None
    win_streak = 0
    loss_streak = 0
    try:
        from trading.trade_journal import strategy_label
        from trading.trade_review import expectancy_pct, review_trades, trip_stats

        review = review_trades(days=max(1, min(days, 90)))
        trips = getattr(review, "trips", None) or []
        stats = trip_stats(trips)
        n_trips = int(getattr(stats, "n", 0) or 0) if stats else 0
        win_rate = getattr(stats, "win_rate", None) if stats else None
        payoff = getattr(stats, "payoff", None) if stats else None
        profit_factor = getattr(stats, "profit_factor", None) if stats else None
        total_pnl = getattr(stats, "total_pnl", None) if stats else None
        expectancy = expectancy_pct(stats)
        win_streak, loss_streak = _streaks_from_trips(list(trips))
        by_day: dict[str, float] = {}
        strat_groups: dict[str, list] = {}
        for t in trips:
            try:
                exit_t = getattr(t, "exit_time", None) or getattr(t, "exit_at", None)
                if isinstance(exit_t, datetime):
                    key = exit_t.strftime("%Y-%m-%d")
                else:
                    key = str(exit_t)[:10]
                pnl = float(getattr(t, "pnl", 0) or 0)
                by_day[key] = by_day.get(key, 0.0) + pnl
                label = strategy_label(getattr(t, "entry_strategy", "") or "기타")
                strat_groups.setdefault(label, []).append(t)
            except (TypeError, ValueError):
                continue
        cum = 0.0
        for day in sorted(by_day):
            cum += by_day[day]
            daily.append({"date": day, "pnl": round(by_day[day], 0), "cum_pnl": round(cum, 0)})
        max_drawdown = _max_drawdown_from_cum(daily)
        max_drawdown_pct = _max_drawdown_pct(daily)
        reason_counts: dict[str, int] = {}
        for t in trips:
            cat = str(getattr(t, "exit_category", "") or getattr(t, "exit_reason", "") or "기타")
            reason_counts[cat] = reason_counts.get(cat, 0) + 1
        exit_reasons = [
            {"reason": k, "count": v}
            for k, v in sorted(reason_counts.items(), key=lambda x: -x[1])[:12]
        ]
        for label, group in sorted(strat_groups.items(), key=lambda x: -len(x[1]))[:8]:
            st = trip_stats(group)
            by_strategy.append(
                {
                    "strategy": label,
                    "n": int(getattr(st, "n", 0) or 0) if st else len(group),
                    "win_rate": getattr(st, "win_rate", None) if st else None,
                    "total_pnl": getattr(st, "total_pnl", None) if st else None,
                }
            )
    except Exception as exc:
        warnings.append(f"analytics:{type(exc).__name__}")

    try:
        from utils.dashboard_events import load_dashboard_events

        skip_counts: dict[str, int] = {}
        today = datetime.now(_KST).strftime("%Y-%m-%d")
        for ev in load_dashboard_events(limit=300):
            body = str(ev.get("body") or "")
            title = str(ev.get("title") or "")
            blob = f"{title}\n{body}"
            if "스킵" in blob or "차단" in blob or "HALT" in blob or "보류" in blob:
                key = title[:60] or "스킵/차단"
                skip_counts[key] = skip_counts.get(key, 0) + 1
        guard_skips = [
            {"reason": k, "count": v, "today": False}
            for k, v in sorted(skip_counts.items(), key=lambda x: -x[1])[:8]
        ]
        # mark today's share cheaply
        today_counts: dict[str, int] = {}
        for ev in load_dashboard_events(limit=200):
            ts = str(ev.get("ts") or "")
            if not ts.startswith(today):
                continue
            title = str(ev.get("title") or "")
            body = str(ev.get("body") or "")
            blob = f"{title}\n{body}"
            if "스킵" in blob or "차단" in blob or "HALT" in blob or "보류" in blob:
                key = title[:60] or "스킵/차단"
                today_counts[key] = today_counts.get(key, 0) + 1
        for row in guard_skips:
            row["today_count"] = today_counts.get(row["reason"], 0)
    except Exception:
        pass

    return scrub_secrets(
        {
            "days": days,
            "n_trips": n_trips,
            "win_rate": win_rate,
            "payoff": payoff,
            "profit_factor": profit_factor,
            "expectancy": expectancy,
            "total_pnl": total_pnl,
            "max_drawdown": max_drawdown,
            "max_drawdown_pct": max_drawdown_pct,
            "win_streak": win_streak,
            "loss_streak": loss_streak,
            "daily_pnl": daily,
            "exit_reasons": exit_reasons,
            "by_strategy": by_strategy,
            "guard_skips": guard_skips,
            "guard_reasons": exit_reasons[:12] + guard_skips[:5],  # backward compatible
            "data_warning": "; ".join(warnings) if warnings else "",
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
        }
    )


def load_tickers(*, days: int = 7) -> dict:
    """Top mentioned tickers from dashboard events (stored tickers field). No broker."""
    days = max(1, min(int(days or 7), 7))
    cutoff = (datetime.now(_KST) - timedelta(days=days)).strftime("%Y-%m-%d")
    counts: dict[str, dict[str, int]] = {}
    try:
        from utils.dashboard_events import load_dashboard_events

        for ev in load_dashboard_events(limit=500):
            ts = str(ev.get("ts") or "")
            if ts and ts[:10] < cutoff:
                continue
            cat = str(ev.get("category") or "INFO").upper()
            tickers = ev.get("tickers") or []
            if not tickers:
                continue
            for code in tickers[:8]:
                code = str(code)
                if not code.isdigit() or len(code) != 6:
                    continue
                bucket = counts.setdefault(
                    code, {"code": code, "total": 0, "BUY": 0, "SELL": 0, "STOP": 0, "OTHER": 0}
                )
                bucket["total"] += 1
                if cat in ("BUY", "SELL", "STOP"):
                    bucket[cat] += 1
                else:
                    bucket["OTHER"] += 1
    except Exception:
        pass
    ranked = sorted(counts.values(), key=lambda x: -x["total"])[:20]
    return scrub_secrets(
        {
            "days": days,
            "tickers": ranked,
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
            "data_warning": "",
        }
    )


_event_stats_cache: dict[str, Any] = {"mtime": None, "payload": None}


def load_event_stats(*, hours: int = 24) -> dict:
    """Hourly BUY/SELL/STOP/ERROR counts for last N hours. Cached by event file mtime."""
    hours = max(1, min(int(hours or 24), 48))
    try:
        from utils.dashboard_events import event_file_mtime, load_dashboard_events

        mtime = event_file_mtime()
        cached = _event_stats_cache.get("payload")
        if (
            cached is not None
            and _event_stats_cache.get("mtime") == mtime
            and cached.get("hours") == hours
        ):
            return scrub_secrets(cached)

        now = datetime.now(_KST)
        start = now - timedelta(hours=hours)
        # buckets newest-first labels later; index 0 = oldest hour in window
        buckets: list[dict] = []
        for i in range(hours):
            slot = start + timedelta(hours=i)
            buckets.append(
                {
                    "hour": slot.strftime("%Y-%m-%dT%H:00"),
                    "BUY": 0,
                    "SELL": 0,
                    "STOP": 0,
                    "ERROR": 0,
                    "OTHER": 0,
                    "total": 0,
                }
            )
        cutoff_iso = start.isoformat(timespec="seconds")
        error_counts: dict[str, int] = {}
        for ev in load_dashboard_events(limit=800):
            ts = str(ev.get("ts") or "")
            if not ts or ts < cutoff_iso[:19]:
                # events are newest-first; once clearly older than window, can stop
                if ts and ts[:10] < cutoff_iso[:10]:
                    break
                continue
            try:
                raw = ts[:19]
                dt = datetime.fromisoformat(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=_KST)
            except ValueError:
                continue
            if dt < start:
                continue
            idx = int((dt - start).total_seconds() // 3600)
            if idx < 0 or idx >= hours:
                continue
            cat = str(ev.get("category") or "INFO").upper()
            key = cat if cat in ("BUY", "SELL", "STOP", "ERROR") else "OTHER"
            buckets[idx][key] += 1
            buckets[idx]["total"] += 1
            if cat == "ERROR":
                title = str(ev.get("title") or "ERROR")[:80]
                error_counts[title] = error_counts.get(title, 0) + 1

        error_titles = [
            {"title": k, "count": v}
            for k, v in sorted(error_counts.items(), key=lambda x: -x[1])[:8]
        ]
        payload = {
            "hours": hours,
            "buckets": buckets,
            "totals": {
                k: sum(b[k] for b in buckets)
                for k in ("BUY", "SELL", "STOP", "ERROR", "OTHER", "total")
            },
            "error_titles": error_titles,
            "as_of": now.isoformat(timespec="seconds"),
            "data_warning": "",
            "cached": False,
        }
        _event_stats_cache["mtime"] = mtime
        _event_stats_cache["payload"] = {**payload, "cached": True}
        return scrub_secrets(payload)
    except Exception as exc:
        return scrub_secrets(
            {
                "hours": hours,
                "buckets": [],
                "totals": {"BUY": 0, "SELL": 0, "STOP": 0, "ERROR": 0, "OTHER": 0, "total": 0},
                "error_titles": [],
                "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
                "data_warning": f"event_stats:{type(exc).__name__}",
            }
        )
