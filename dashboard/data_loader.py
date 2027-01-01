"""Read-only loaders for dashboard APIs. Never call broker REST APIs."""

from __future__ import annotations

import json
import math
import re
import subprocess
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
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


def json_safe(obj: Any) -> Any:
    """JSON 응답에 넣을 수 없는 NaN·무한대·날짜를 안전한 값으로 바꾼다."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, datetime):
        return obj.isoformat(timespec="seconds")
    if obj is None or isinstance(obj, (str, int, bool)):
        return obj
    item = getattr(obj, "item", None)
    if callable(item):
        try:
            return json_safe(item())
        except Exception:
            return str(obj)
    return str(obj)


def _finite_number(value: object) -> float | None:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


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


def _quote_map() -> dict[str, dict]:
    try:
        from utils.account_quotes import load_account_quotes

        return load_account_quotes(_DATA / "account_quotes.json")
    except Exception:
        return {}


def _quote_return(quote: dict | None, entry: float) -> tuple[int, float | None]:
    """r 명령과 같은 계좌 수익률. 시세가 없으면 고점이 아니라 평단을 현재가로 둔다."""
    if not quote:
        return (int(entry) if entry else 0, None)
    cur = int(float(quote.get("cur_prc") or 0))
    rate = quote.get("pl_rt")
    try:
        pnl = None if rate is None or rate == "" else round(float(rate), 2)
    except (TypeError, ValueError):
        pnl = None
    if pnl is None and entry > 0 and cur > 0:
        pnl = _pct(cur - entry, entry)
    return (cur if cur > 0 else (int(entry) if entry else 0), pnl)


def _fallback_mark(raw: dict, entry: float) -> tuple[int, float | None]:
    """시세 스냅샷이 없을 때 저장된 현재가로 수익률을 보여 준다."""
    stored = float(raw.get("last_price") or raw.get("cur_prc") or 0)
    last = int(stored) if stored > 0 else (int(entry) if entry else 0)
    if entry > 0 and stored > 0:
        return last, _pct(stored - entry, entry)
    return last, None


def _external_mark(holding: dict, account: str, code: str, avg: float) -> tuple[int, float | None]:
    snaps, _warn = _read_jsonl_rows(_EXTERNAL_SNAPSHOTS)
    latest = _latest_snapshots(snaps)
    by_code = _latest_snapshot_by_code(snaps)
    code_key = code.zfill(6) if code.isdigit() else code
    snap = latest.get((str(account), code_key))
    price_snap = _newer_snapshot(snap, by_code.get(code_key))
    price = 0.0
    if price_snap:
        price = _num(price_snap.get("price"))
    if price <= 0:
        field_price = holding.get("current_price", holding.get("eval_price"))
        if field_price in (None, "") and holding.get("price") not in (None, ""):
            field_price = holding.get("price")
        price = _num(field_price)
    if price <= 0 or avg <= 0:
        return (int(avg) if avg else 0, None)
    return int(round(price)), _pct(price - avg, avg)


def _ledger_holding_count(acct: object) -> int:
    if not isinstance(acct, dict):
        return 0
    count = 0
    for holding in acct.get("holdings") or []:
        if not isinstance(holding, dict):
            continue
        try:
            if int(float(holding.get("qty") or 0)) > 0 and float(holding.get("avg_price") or 0) > 0:
                count += 1
        except (TypeError, ValueError):
            continue
    return count


def _snapshot_holdings_for_empty_ledger(accounts_map: dict) -> list[dict]:
    """장부에 보유가 없는 계좌만 최근 점검 기록으로 외부 보유를 복원한다."""
    snaps, _warn = _read_jsonl_rows(_EXTERNAL_SNAPSHOTS)
    latest = _latest_snapshots(snaps)
    ledger_accounts = accounts_map if isinstance(accounts_map, dict) else {}
    recovered: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for (account, code), snap in latest.items():
        acct = ledger_accounts.get(account)
        if _ledger_holding_count(acct) > 0:
            continue
        try:
            qty = int(float(snap.get("qty") or 0))
            avg = float(snap.get("avg") or snap.get("avg_price") or 0)
            price = float(snap.get("price") or 0)
        except (TypeError, ValueError):
            continue
        if qty <= 0 or avg <= 0:
            continue
        key = (str(account), str(code))
        if key in seen:
            continue
        seen.add(key)
        recovered.append(
            {
                "account": str(account),
                "code": str(code),
                "name": str(snap.get("name") or code),
                "qty": qty,
                "avg_price": avg,
                "current_price": price if price > 0 else avg,
                "opened_at": str(snap.get("ts") or "")[:32],
                "sector": "",
                "score": snap.get("score"),
                "action_kind": str(snap.get("action_kind") or ""),
                "rebound_target_price": snap.get("rebound"),
                "final_floor_price": snap.get("floor"),
                "from_snapshot": True,
            }
        )
    return recovered


def load_positions() -> dict:
    warnings: list[str] = []
    positions: list[dict] = []
    seen_codes: set[str] = set()
    quotes = _quote_map()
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
            code = str(raw.get("stk_cd") or "").strip()
            code = code.zfill(6) if code.isdigit() else code
            if code:
                seen_codes.add(code)
            quote = quotes.get(code)
            if quote and float(quote.get("avg_prc") or 0) > 0:
                entry = float(quote.get("avg_prc") or entry)
            last, pnl = _quote_return(quote, entry)
            if pnl is None:
                last, pnl = _fallback_mark(raw, entry)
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
    if w and not str(w).startswith("missing:"):
        warnings.append(w)
    for batch in (deferred.get("items", []) if isinstance(deferred, dict) else []) or []:
        if not isinstance(batch, dict):
            continue
        for order in batch.get("orders") or []:
            if not isinstance(order, dict):
                continue
            try:
                avg = float(order.get("avg_price") or order.get("price") or 0)
                code = str(order.get("code") or "").strip()
                code = code.zfill(6) if code.isdigit() else code
                if code:
                    seen_codes.add(code)
                quote = quotes.get(code)
                last, pnl = _quote_return(quote, avg)
                if quote is None:
                    last = int(float(order.get("price") or avg) or 0)
                positions.append(
                    {
                        "source": "deferred_sell",
                        "name": _resolve_display_name(order.get("code"), order.get("name"), name_map),
                        "qty": int(order.get("qty") or 0),
                        "status": "deferred",
                        "entry_price": int(avg) if avg else 0,
                        "last_price": last,
                        "pnl_pct": pnl,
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
    external_rows: list[tuple[str, dict]] = []
    if isinstance(accounts, dict):
        for acct_name, acct in accounts.items():
            if not isinstance(acct, dict):
                continue
            for h in acct.get("holdings") or []:
                if isinstance(h, dict):
                    external_rows.append((str(acct_name), h))
    recovered_rows = _snapshot_holdings_for_empty_ledger(accounts if isinstance(accounts, dict) else {})
    if recovered_rows:
        warnings = [item for item in warnings if item != "missing:external_accounts.json"]
        warnings.append("external_snapshot:ledger_empty")
        for h in recovered_rows:
            external_rows.append((str(h.get("account") or ""), h))
    for acct_name, h in external_rows:
        try:
            avg = float(h.get("avg_price") or 0)
            code = str(h.get("code") or "").strip()
            last, pnl = _external_mark(h, str(acct_name), code, avg)
            positions.append(
                {
                    "source": f"external:{acct_name}",
                    "name": _resolve_display_name(h.get("code"), h.get("name"), name_map),
                    "qty": int(h.get("qty") or 0),
                    "status": "external",
                    "entry_price": int(avg) if avg else 0,
                    "last_price": last,
                    "pnl_pct": pnl,
                    "hard_stop": 0,
                    "stop_price": 0,
                    "tp1": 0,
                    "tp2": 0,
                    "trail_floor": 0,
                    "atr_pct": 0.0,
                    "stage": 0,
                    "holding_days": _holding_days(str(h.get("opened_at") or "")),
                    "registered_at": str(h.get("opened_at") or "")[:32],
                    "account_label": str(acct_name),
                }
            )
        except (TypeError, ValueError):
            continue

    for code, quote in quotes.items():
        if code in seen_codes:
            continue
        try:
            avg = float(quote.get("avg_prc") or 0)
            last, pnl = _quote_return(quote, avg)
            qty = int(quote.get("qty") or 0)
            if qty <= 0:
                continue
            positions.append(
                {
                    "source": "account",
                    "name": _resolve_display_name(code, quote.get("name"), name_map),
                    "qty": qty,
                    "status": "held",
                    "entry_price": int(avg) if avg else 0,
                    "last_price": last,
                    "pnl_pct": pnl,
                    "hard_stop": 0,
                    "stop_price": 0,
                    "tp1": 0,
                    "tp2": 0,
                    "trail_floor": 0,
                    "atr_pct": 0.0,
                    "stage": 0,
                    "holding_days": None,
                    "registered_at": "",
                }
            )
        except (TypeError, ValueError):
            continue

    gap, w = _safe_json(_DATA / "pending_gap_queue.json", {"items": []})
    if w and not str(w).startswith("missing:"):
        warnings.append(w)
    gap_count = 0
    if isinstance(gap, dict):
        items = gap.get("items") or []
        if isinstance(items, list):
            gap_count = sum(1 for x in items if isinstance(x, dict) and x.get("status") == "waiting")

    for pos in positions:
        pos["source_label"] = source_label(pos.get("source"))
        pos["status_label"] = status_label(pos.get("status"))
    return {
        "positions": scrub_secrets(positions),
        "active_stop_count": sum(1 for p in positions if p.get("source") == "auto_stop"),
        "gap_waiting": gap_count,
        "data_warning": "; ".join(warnings) if warnings else "",
        "warning_labels": warning_labels(warnings),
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


_FILL_LOOKBACK_DAYS = 14
_STOP_STRATEGY_MARKERS = ("손절", "auto_stop", "자동 청산", "trst", "트레일링")
_TAKE_STRATEGY_MARKERS = ("익절", "stls_익절", "take_profit", "tp1", "tp2")
_JOURNAL_GRACE_SEC = 90


def _strategy_label(tag: str) -> str:
    try:
        return review_strategy_label(tag) or "전략 기록 없음"
    except Exception:
        return tag or "전략 기록 없음"


def _fill_amount(row: dict) -> int:
    try:
        return int(row.get("price") or 0) * int(row.get("qty") or 0)
    except (TypeError, ValueError):
        return 0


def _fill_strategy_line(label: str) -> str:
    text = str(label or "").strip() or "전략 기록 없음"
    if text.startswith("전략"):
        return text
    return f"전략 {text}"


def _fill_is_stop(strategy: str) -> bool:
    """매도 체결이 손절·청산·트레일링인지. 익절은 따로 가른다."""
    blob = f"{strategy} {_strategy_label(strategy)}".lower()
    return any(marker.lower() in blob for marker in _STOP_STRATEGY_MARKERS)


def _reason_head(reason: str) -> str:
    return str(reason or "").split(" · ")[0].strip()


def _fill_exit_kind(strategy: str, reason: str = "") -> str:
    """매도 체결을 손절·익절·일반 매도로 가른다. 전략 태그와 주문 사유의 앞부분만 본다."""
    tag = str(strategy or "").strip()
    label = _strategy_label(tag)
    head = _reason_head(reason)
    tag_blob = f"{tag} {label}"
    if any(marker.lower() in tag_blob.lower() for marker in _TAKE_STRATEGY_MARKERS):
        return "TAKE"
    if "손절" in tag:
        return "STOP"
    if tag == "auto_stop" or label == "자동 청산":
        if "익절" in head:
            return "TAKE"
        return "STOP"
    if _fill_is_stop(tag):
        return "STOP"
    if "익절" in head:
        return "TAKE"
    return "SELL"


def _load_sell_journal() -> list[dict]:
    try:
        from trading.trade_journal import load_journal
    except Exception:
        return []
    rows: list[dict] = []
    try:
        raw_rows = load_journal()
    except Exception:
        return []
    for raw in raw_rows:
        if str(raw.get("구분") or "").strip().lower() not in ("sell", "매도"):
            continue
        try:
            when = datetime.strptime(str(raw.get("일시") or "")[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        rows.append(
            {
                "time": when,
                "code": str(raw.get("코드") or "").strip(),
                "name": str(raw.get("종목명") or "").strip(),
                "reason": str(raw.get("사유") or "").strip(),
            }
        )
    rows.sort(key=lambda row: row["time"])
    return rows


def _journal_reason_for(fill_time: datetime, code: str, name: str, journal: list[dict]) -> str:
    limit = fill_time + timedelta(seconds=_JOURNAL_GRACE_SEC)
    best = ""
    for row in journal:
        if row["time"] > limit:
            break
        if row["time"].date() != fill_time.date():
            continue
        same = (code and row["code"] and code == row["code"]) or (name and row["name"] == name)
        if same:
            best = row["reason"]
    return best


def _fill_mode_label(path: Path) -> str:
    name = path.name
    if name.endswith("_real.csv"):
        return "실전"
    if name.endswith("_paper.csv"):
        return "모의"
    return "기록"


def _read_fill_csv(path: Path, journal: list[dict] | None = None) -> list[dict]:
    import csv

    rows: list[dict] = []
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for raw in reader:
                when = str(raw.get("체결시간") or "").strip()
                if not when or when.startswith("#"):
                    continue
                try:
                    filled_at = datetime.strptime(when[:19], "%Y-%m-%d %H:%M:%S")
                    price = int(float(str(raw.get("가격") or 0).replace(",", "")))
                    qty = int(float(str(raw.get("수량") or 0).replace(",", "")))
                except (TypeError, ValueError):
                    continue
                side = str(raw.get("매수매도") or "").strip()
                name = str(raw.get("종목명") or "").strip()
                if price <= 0 or qty <= 0 or side not in ("매수", "매도") or not name:
                    continue
                strategy = str(raw.get("전략") or "").strip() or "미상"
                reason = ""
                if side == "매수":
                    category = "BUY"
                    side_label = "매수"
                else:
                    reason = _journal_reason_for(
                        filled_at,
                        str(raw.get("종목코드") or "").strip(),
                        name,
                        journal or [],
                    )
                    kind = _fill_exit_kind(strategy, reason)
                    if kind == "STOP":
                        category = "STOP"
                        side_label = "손절"
                    elif kind == "TAKE":
                        category = "TAKE"
                        side_label = "익절"
                    else:
                        category = "SELL"
                        side_label = "매도"
                rows.append(
                    {
                        "time": filled_at,
                        "name": name,
                        "side": side,
                        "side_label": side_label,
                        "category": category,
                        "price": price,
                        "qty": qty,
                        "strategy": strategy,
                        "strategy_label": _strategy_label(strategy),
                        "mode_label": _fill_mode_label(path),
                        "code": str(raw.get("종목코드") or "").strip(),
                        "reason": reason,
                    }
                )
    except OSError:
        return []
    return rows


def load_recent_trade_fills(days: int = _FILL_LOOKBACK_DAYS) -> list[dict]:
    """최근 거래일 체결 CSV. 주말과 거래소 휴장일 파일은 직전 거래일 중복이라 읽지 않는다."""
    from utils.krx_calendar import is_krx_trading_day
    from utils.trade_log_paths import existing_logs_for_day

    span = max(1, min(int(days or _FILL_LOOKBACK_DAYS), 90))
    end = datetime.now(_KST).date()
    fills: list[dict] = []
    journal = _load_sell_journal()
    for offset in range(span):
        day = end - timedelta(days=offset)
        if not is_krx_trading_day(day):
            continue
        paths = existing_logs_for_day(day.strftime("%Y%m%d"))
        modern = [p for p in paths if p.name.endswith(("_paper.csv", "_real.csv"))]
        chosen = modern or paths
        for path in chosen:
            fills.extend(_read_fill_csv(path, journal))
    fills.sort(key=lambda row: row["time"], reverse=True)
    return fills


def load_trade_fill_events(
    *,
    category: str | None = None,
    q: str | None = None,
    limit: int = 100,
    days: int = _FILL_LOOKBACK_DAYS,
) -> dict:
    """개요 매수·매도/손절/익절 필터용 실제 체결 이력. 이벤트 문구 분류는 쓰지 않는다."""
    cat = str(category or "").strip().upper()
    query = str(q or "").strip()
    limit = max(1, min(int(limit or 100), 500))
    fills = load_recent_trade_fills(days)
    if cat == "BUY":
        fills = [row for row in fills if row["category"] == "BUY"]
    elif cat == "SELL":
        fills = [row for row in fills if row["category"] in ("SELL", "STOP", "TAKE")]
    if query:
        fills = [
            row
            for row in fills
            if query in row["name"] or (query.isdigit() and query in row["code"])
        ]
    names: list[str] = []
    for row in fills:
        if row["name"] not in names:
            names.append(row["name"])
    buy_count = sum(1 for row in fills if row["category"] == "BUY")
    sell_count = sum(1 for row in fills if row["category"] == "SELL")
    stop_count = sum(1 for row in fills if row["category"] == "STOP")
    take_count = sum(1 for row in fills if row["category"] == "TAKE")
    stop_amount = sum(_fill_amount(row) for row in fills if row["category"] == "STOP")
    take_amount = sum(_fill_amount(row) for row in fills if row["category"] == "TAKE")
    events = []
    for row in fills[:limit]:
        when = row["time"]
        amount = _fill_amount(row)
        exit_fill = row["category"] in ("STOP", "TAKE")
        title = f"{row['name']} {row['qty']}주 · {row['price']:,}원"
        if exit_fill:
            title += f" · 매도 {amount:,}원"
        body_lines = [
            f"체결 시각 {when:%Y-%m-%d %H:%M:%S}",
            f"종목 {row['name']}",
            f"구분 {row['side_label']}",
            f"수량 {row['qty']}주",
            f"가격 {row['price']:,}원",
        ]
        if exit_fill:
            body_lines.append(f"매도 금액 {amount:,}원")
        body_lines.append(_fill_strategy_line(row["strategy_label"]))
        reason_head = _reason_head(row.get("reason") or "")
        if reason_head:
            body_lines.append(f"사유 {reason_head}")
        body_lines.append(f"계좌 {row['mode_label']}")
        events.append(
            {
                "ts": when.replace(tzinfo=_KST).isoformat(timespec="seconds"),
                "category": row["category"],
                "title": title,
                "body": "\n".join(body_lines),
                "names": [row["name"]],
                "source": "fill",
                "qty": row["qty"],
                "price": row["price"],
                "amount": amount,
                "side_label": row["side_label"],
            }
        )
    return scrub_secrets(
        {
            "events": events,
            "data_warning": "" if events else "no_fills",
            "fill_summary": {
                "count": len(fills),
                "shown": len(events),
                "name_count": len(names),
                "names": names[:12],
                "buy_count": buy_count,
                "sell_count": sell_count,
                "stop_count": stop_count,
                "take_count": take_count,
                "stop_amount": stop_amount,
                "take_amount": take_amount,
                "lookback_days": max(1, min(int(days or _FILL_LOOKBACK_DAYS), 90)),
            },
        }
    )


_JOB_NAME_KO = {
    "renewal": "토큰 갱신",
    "morning": "오전 매수 후보",
    "pick": "내일의 매수 후보",
    "sell": "정기 매도 진단",
    "buy": "정기 자동매수",
    "real": "타사 계좌 점검",
    "perf": "추천·복기 성과 갱신",
    "briefing": "AI 시스템 브리핑",
    "gitsync": "GitHub 자동 업로드",
    "elevate": "AI 고도화 제안",
    "rsv": "사용자 예약 명령",
    "eod_digest": "장후 외부계좌 로그 요약",
    "deferred_sells": "장 개시 유예매도 재개",
    "resume_monitors": "장 개시 모니터 재개",
    "hold_close": "보유기간 검증",
    "hold_catchup": "보유기간 미매도 청산",
}
_RUN_STATUS_KO = {"ok": "성공", "error": "실패", "skipped": "건너뜀", "running": "실행 중"}
_PICK_HISTORY = _ROOT / "logs" / "nextday_pick" / "pick_history.jsonl"
_MORNING_HISTORY = _ROOT / "logs" / "nextday_pick" / "morning_history.jsonl"


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _history_event(ts: str, category: str, title: str, body_lines: list[str], names: list[str], source: str) -> dict:
    from utils.dashboard_events import local_code_name_map, scrub_stock_codes

    name_map = local_code_name_map()
    clean_names = []
    for name in names:
        text = scrub_stock_codes(str(name or ""), name_map).strip()
        if text and text not in clean_names and not text.isdigit():
            clean_names.append(text)
    return {
        "ts": str(ts or ""),
        "category": category,
        "title": scrub_stock_codes(title, name_map)[:160],
        "body": scrub_stock_codes("\n".join(body_lines), name_map)[:8000],
        "names": clean_names[:20],
        "source": source,
    }


def _schedule_run_events() -> list[dict]:
    from utils.schedule_status import RUNS_PATH, sanitize_error

    events = []
    for row in _read_jsonl(RUNS_PATH):
        job_key = str(row.get("job_key") or "").strip()
        status = str(row.get("status") or "").strip()
        name = _JOB_NAME_KO.get(job_key, job_key or "스케줄")
        status_ko = _RUN_STATUS_KO.get(status, status or "기록")
        slot = str(row.get("slot") or "").strip()
        duration = int(row.get("duration_ms") or 0)
        error = sanitize_error(str(row.get("error") or ""))
        body = [
            f"실행 시각 {str(row.get('at') or '')[:19].replace('T', ' ')}",
            f"작업 {name}",
            f"결과 {status_ko}",
        ]
        if slot:
            body.append(f"예정 시각 {slot}")
        if duration:
            body.append(f"소요 {duration}ms")
        if error:
            body.append(f"오류 {error}")
        events.append(
            _history_event(
                str(row.get("at") or ""),
                "SCHEDULE",
                f"{name} · {status_ko}",
                body,
                [],
                "schedule_run",
            )
        )
    return events


def _recommend_events() -> list[dict]:
    events = []
    seen: set[tuple] = set()
    for path, mode_label, time_key, item_key in (
        (_PICK_HISTORY, "내일의 매수 후보", "run_at", "picks"),
        (_MORNING_HISTORY, "오전 매수 후보", "ts", "items"),
    ):
        for row in _read_jsonl(path):
            items = row.get(item_key) if isinstance(row.get(item_key), list) else []
            names = []
            for item in items:
                if isinstance(item, dict):
                    name = str(item.get("name") or "").strip()
                    if name and name not in names:
                        names.append(name)
            ts = str(row.get(time_key) or "")
            key = (ts, mode_label, tuple(names))
            if key in seen:
                continue
            seen.add(key)
            body = [
                f"추천 시각 {ts[:19].replace('T', ' ')}",
                f"구분 {mode_label}",
                f"종목 {len(names)}개",
            ]
            if names:
                body.append("목록 " + ", ".join(names[:12]))
            events.append(
                _history_event(
                    ts,
                    "RECOMMEND",
                    f"{mode_label} {len(names)}종목",
                    body,
                    names,
                    "recommend",
                )
            )
    return events


def _deploy_notice_events() -> list[dict]:
    from utils.changelog import load_change_notices

    events = []
    for row in load_change_notices():
        title = str(row.get("title") or "배포 변경").strip()
        pr = row.get("pr")
        pr_label = f"PR #{pr}" if pr else "배포 기록"
        details = row.get("details") if isinstance(row.get("details"), list) else []
        body = [
            f"배포 시각 {str(row.get('at') or '')[:19].replace('T', ' ')}",
            pr_label,
            str(row.get("summary") or "").strip(),
        ]
        body.extend(str(item).strip() for item in details[:6] if str(item).strip())
        events.append(
            _history_event(
                str(row.get("at") or ""),
                "DEPLOY",
                f"{pr_label} · {title}",
                [line for line in body if line],
                [],
                "deploy_notice",
            )
        )
    return events


def _ops_error_events() -> list[dict]:
    from utils.dashboard_events import EVENTS_PATH
    from utils.ops_events import EVENTS_PATH as OPS_PATH

    events = []
    seen: set[tuple[str, str, str]] = set()

    def add(ts: str, source: str, message: str) -> None:
        key = (str(ts or "")[:19], str(source or ""), str(message or "")[:200])
        if key in seen or not message:
            return
        seen.add(key)
        label = source.replace("ops:", "") or "운영"
        events.append(
            _history_event(
                ts,
                "ERROR",
                f"{label} · {message[:80]}",
                [
                    f"발생 시각 {str(ts or '')[:19].replace('T', ' ')}",
                    f"출처 {label}",
                    f"내용 {message}",
                ],
                [],
                "ops_error",
            )
        )

    for row in _read_jsonl(OPS_PATH):
        level = str(row.get("level") or "error").lower()
        if level not in ("error", "critical", "fail"):
            continue
        add(str(row.get("at") or ""), str(row.get("source") or ""), str(row.get("message") or ""))

    event_files = [EVENTS_PATH]
    event_files.extend(sorted(EVENTS_PATH.parent.glob("dashboard_events_*.jsonl")))
    for path in event_files:
        for row in _read_jsonl(path):
            source = str(row.get("source") or "")
            if not source.startswith("ops:"):
                continue
            if str(row.get("category") or "").upper() != "ERROR":
                continue
            add(str(row.get("ts") or ""), source, str(row.get("body") or row.get("title") or ""))
    return events


def _history_sort_key(item: dict) -> tuple[int, float, str]:
    parsed = _parse_iso(str(item.get("ts") or ""))
    if parsed is None:
        return (0, 0.0, str(item.get("ts") or ""))
    return (1, parsed.timestamp(), str(item.get("ts") or ""))


def _history_page(rows: list[dict], *, category: str, limit: int) -> list[dict]:
    """한 종류 기록이 최근 목록을 채워도, 같은 필터의 다른 종류가 첫 화면에 남게 한다."""
    if len(rows) <= limit:
        return list(rows)
    if category == "DEPLOY":
        primary_source, secondary_source = "ops_error", "deploy_notice"
    elif category == "SCHEDULE":
        primary_source, secondary_source = "schedule_run", "recommend"
    else:
        return rows[:limit]
    primary = [item for item in rows if item.get("source") == primary_source]
    secondary = [item for item in rows if item.get("source") == secondary_source]
    if not primary or not secondary:
        return rows[:limit]
    reserve = min(len(primary), max(8, limit // 4), limit - 1)
    picked = primary[:reserve] + secondary[: max(0, limit - reserve)]
    if len(picked) < limit:
        picked.extend(primary[reserve : reserve + (limit - len(picked))])
    picked.sort(key=_history_sort_key, reverse=True)
    return picked[:limit]


def load_overview_history_events(
    *,
    category: str | None = None,
    q: str | None = None,
    limit: int = 100,
) -> dict:
    """개요 스케줄/추천·배포/오류 필터. 알림 문구 키워드가 아니라 실제 기록을 보여 준다."""
    cat = str(category or "").strip().upper()
    query = str(q or "").strip().lower()
    limit = max(1, min(int(limit or 100), 500))
    if cat == "SCHEDULE":
        rows = _schedule_run_events() + _recommend_events()
    elif cat == "DEPLOY":
        rows = _deploy_notice_events() + _ops_error_events()
    else:
        rows = []
    rows.sort(key=_history_sort_key, reverse=True)
    if query:
        rows = [
            item
            for item in rows
            if query in f"{item.get('title')}\n{item.get('body')}\n{' '.join(item.get('names') or [])}".lower()
        ]
    schedule_count = sum(1 for item in rows if item.get("source") == "schedule_run")
    recommend_count = sum(1 for item in rows if item.get("source") == "recommend")
    deploy_count = sum(1 for item in rows if item.get("source") == "deploy_notice")
    error_count = sum(1 for item in rows if item.get("source") == "ops_error")
    events = _history_page(rows, category=cat, limit=limit)
    return scrub_secrets(
        {
            "events": events,
            "data_warning": "" if events else "no_history",
            "history_summary": {
                "count": len(rows),
                "shown": len(events),
                "schedule_count": schedule_count,
                "recommend_count": recommend_count,
                "deploy_count": deploy_count,
                "error_count": error_count,
            },
        }
    )


def _count_today_events() -> dict:
    from utils.dashboard_events import load_dashboard_events

    today = datetime.now(_KST).strftime("%Y-%m-%d")
    events = load_dashboard_events(limit=500)
    guards = 0
    latest_briefing = ""
    for ev in events:
        ts = str(ev.get("ts") or "")
        if not ts.startswith(today):
            continue
        cat = ev.get("category")
        title = str(ev.get("title") or "")
        body = str(ev.get("body") or "")
        blob = f"{title}\n{body}".lower()
        if "guard" in blob or "스킵" in blob or "차단" in blob or "halt" in blob:
            guards += 1
        if cat == "BRIEFING" and not latest_briefing:
            latest_briefing = title or body.splitlines()[0][:80]
    today_fills = [
        row for row in load_recent_trade_fills(days=1) if row["time"].strftime("%Y-%m-%d") == today
    ]
    buys = sum(1 for row in today_fills if row["category"] == "BUY")
    sells = sum(1 for row in today_fills if row["category"] in ("SELL", "STOP", "TAKE"))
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
            "warning_labels": warning_labels(warnings),
            **counts,
        }
    )


def _fmt_trip_ts(value: Any) -> str:
    if isinstance(value, datetime):
        try:
            return value.astimezone(_KST).strftime("%m-%d %H:%M")
        except Exception:
            return value.strftime("%m-%d %H:%M")
    return str(value or "")[:16]


_HOLD_STRATEGY_LABEL = {"단타": "단타(단기)", "역매공파": "역매공파", "스윙": "스윙"}
_HOLD_RULE_TEXT = {
    "단타": "당일 15:15까지 청산, 못 팔면 다음 거래일 10:00 강제 청산",
    "역매공파": "최대 5영업일 또는 달력 7일",
    "스윙": "최대 10영업일 또는 달력 14일",
}
_HOLD_EXIT_MARKERS = ("보유 기한", "만기 청산", "당일 청산", "강제 청산", "hold_expiry")
_HOLD_VERDICT_LABEL = {
    "within": "기한 안에 매도",
    "deadline": "기한 만기일에 매도",
    "expiry": "보유 기한 만기로 매도",
    "overdue": "기한이 지난 뒤 매도",
    "open_overdue": "기한이 지났는데 아직 보유",
    "unknown": "전략 기록 없음",
}


def _dashboard_now() -> datetime:
    return datetime.now(_KST)


def _trip_local_dt(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value
    try:
        return value.astimezone(_KST).replace(tzinfo=None)
    except Exception:
        return value.replace(tzinfo=None)


def _known_hold_strategy(raw: Any) -> str:
    key = str(raw or "").strip()
    return key if key in _HOLD_STRATEGY_LABEL else ""


def _strategy_from_hold_text(*parts: Any) -> str:
    blob = " ".join(str(part or "") for part in parts)
    if not blob.strip():
        return ""
    try:
        from trading.condition_strategy import DEFAULT_STRATEGY_KEY, match_strategy_key

        key = match_strategy_key(blob)
        if key and key != DEFAULT_STRATEGY_KEY:
            return _known_hold_strategy(key)
    except Exception:
        pass
    for key in ("역매공파", "스윙", "단타"):
        if key in blob:
            return key
    if "단기" in blob:
        return "단타"
    return ""


def _meta_for_code(code: str, meta_map: dict) -> dict:
    from utils.formatters import normalize_stk_cd

    norm = normalize_stk_cd(code)
    if not isinstance(meta_map, dict):
        return {}
    for key in (norm, str(code or ""), f"A{norm}" if norm else ""):
        row = meta_map.get(key) if key else None
        if isinstance(row, dict):
            return row
    return {}


def _journal_buy_text(code: str, name: str, entry_dt: datetime | None, journal: list) -> str:
    from utils.formatters import normalize_stk_cd

    norm = normalize_stk_cd(code) if code else ""
    best = ""
    best_gap = None
    for row in journal or []:
        if not isinstance(row, dict):
            continue
        side = str(row.get("구분") or "").strip().lower()
        if side not in ("buy", "매수"):
            continue
        row_code = normalize_stk_cd(row.get("코드") or "")
        row_name = str(row.get("종목명") or "").strip()
        if norm and row_code and row_code != norm:
            continue
        if not norm and name and row_name != name:
            continue
        if norm and not row_code and name and row_name != name:
            continue
        stamp = str(row.get("일시") or "")
        gap = 0.0
        if entry_dt is not None and stamp:
            try:
                when = datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S")
                gap = abs((when - entry_dt).total_seconds())
                if gap > 3 * 86400:
                    continue
            except ValueError:
                gap = 0.0
        text = " ".join(
            str(row.get(key) or "") for key in ("사유", "전략", "종목명")
        )
        if best_gap is None or gap < best_gap:
            best = text
            best_gap = gap
    return best


def _meta_bought_matches_entry(bought: str, entry_day: date | None) -> bool:
    """매수일이 진입일보다 앞서고 스윙 보유 기한 안이면 같은 보유 기록으로 본다.

    진입일보다 늦은 매수일은 다른 보유로 보고 쓰지 않는다.
    """
    if not entry_day or not bought:
        return True
    try:
        bought_day = date.fromisoformat(bought[:10])
    except ValueError:
        return False
    if bought_day > entry_day:
        return False
    return (entry_day - bought_day).days <= 14


def _hold_deadline_day(strategy: str, bought: date) -> date | None:
    """규칙이 처음 매도를 요구하는 날. 단타는 다음 거래일까지 만기일로 본다."""
    from trading.condition_strategy import count_business_days, evaluate_hold_expiry

    if strategy == "단타":
        day = bought + timedelta(days=1)
        for _ in range(10):
            if count_business_days(bought, day) >= 1:
                return day
            day += timedelta(days=1)
        return None
    meta = {"strategy_key": strategy, "bought_date": bought.isoformat()}
    for offset in range(0, 32):
        day = bought + timedelta(days=offset)
        due_morning = evaluate_hold_expiry(meta, day, "10:00")[0]
        due_close = evaluate_hold_expiry(meta, day, "15:15")[0]
        if due_morning or due_close:
            return day
    return None


def _hold_check_for_trip(
    trip: Any,
    *,
    meta_map: dict | None = None,
    journal: list | None = None,
) -> dict[str, Any]:
    """청산 1건이 단타·역매공파·스윙 보유 기한 안에 팔렸는지 판정. 종목코드는 넣지 않는다."""
    from trading.condition_strategy import count_business_days

    entry_dt = _trip_local_dt(getattr(trip, "entry_time", None))
    exit_dt = _trip_local_dt(getattr(trip, "exit_time", None))
    entry_day = entry_dt.date() if entry_dt else None
    exit_day = exit_dt.date() if exit_dt else None
    hold_bdays = count_business_days(entry_day, exit_day) if entry_day and exit_day else None
    hold_cdays = (exit_day - entry_day).days if entry_day and exit_day else None
    code = str(getattr(trip, "code", "") or "")
    name = str(getattr(trip, "name", "") or "")
    reason = str(getattr(trip, "exit_reason", "") or "")
    category = str(getattr(trip, "exit_category", "") or "")
    entry_reason = str(getattr(trip, "entry_reason", "") or "")
    strategy = _strategy_from_hold_text(
        entry_reason,
        reason,
        category,
        getattr(trip, "entry_strategy", ""),
        getattr(trip, "exit_strategy", ""),
    )
    if not strategy:
        strategy = _strategy_from_hold_text(_journal_buy_text(code, name, entry_dt, journal or []))
    if not strategy and code:
        meta = _meta_for_code(code, meta_map or {})
        meta_key = _known_hold_strategy(meta.get("strategy_key"))
        bought = str(meta.get("bought_date") or "")[:10]
        fresh = _meta_bought_matches_entry(bought, entry_day)
        if meta_key and fresh:
            strategy = meta_key
            cond_name = str(meta.get("primary_cond_name") or "")
            if not strategy:
                strategy = _strategy_from_hold_text(cond_name)
    label = _HOLD_STRATEGY_LABEL.get(strategy, "미지정")
    rule = _HOLD_RULE_TEXT.get(strategy, "")
    expiry_sell = any(marker in f"{reason} {category}" for marker in _HOLD_EXIT_MARKERS)
    verdict = "unknown"
    if strategy and entry_day and exit_day:
        deadline = _hold_deadline_day(strategy, entry_day)
        if expiry_sell and (deadline is None or exit_day <= deadline):
            verdict = "expiry"
        elif deadline and exit_day > deadline:
            verdict = "overdue"
        elif deadline and exit_day == deadline:
            verdict = "expiry" if expiry_sell else "deadline"
        else:
            verdict = "within"
        if strategy == "단타" and exit_day == entry_day and exit_dt and exit_dt.strftime("%H:%M") > "15:15":
            if verdict == "within":
                verdict = "deadline"
    elif strategy and not (entry_day and exit_day):
        verdict = "unknown"
    verdict_label = _HOLD_VERDICT_LABEL.get(verdict, "전략 기록 없음")
    if verdict == "unknown":
        check = "단타·역매공파·스윙 전략 기록을 찾지 못해 보유기간 기준을 적용하지 못했습니다."
    elif verdict == "overdue":
        check = f"{label} 기준({rule})보다 늦게 팔렸습니다."
    elif verdict == "open_overdue":
        check = f"{label} 기준({rule})이 지났는데 아직 보유 중입니다."
    elif verdict == "expiry":
        check = f"{label} 보유 기한 규칙에 따라 매도된 기록입니다."
    elif verdict == "deadline":
        check = f"{label} 기한 만기일에 매도됐습니다. 기준은 {rule}입니다."
    else:
        check = f"{label} 보유 기한 안에 매도됐습니다. 기준은 {rule}입니다."
    return {
        "hold_strategy": label,
        "hold_rule": rule,
        "hold_bdays": hold_bdays,
        "hold_cdays": hold_cdays,
        "hold_verdict": verdict,
        "hold_verdict_label": verdict_label,
        "hold_check": check,
    }


def _open_hold_checks(meta_map: dict | None = None, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """보유 중인 종목 가운데 전략 기한이 지난 건. 종목코드는 넣지 않는다."""
    from trading.condition_strategy import count_business_days, evaluate_hold_expiry

    stamp = now or _dashboard_now().replace(tzinfo=None)
    today = stamp.date()
    hhmm = stamp.strftime("%H:%M")
    auto, _warn = _safe_json(_DATA / "auto_stops.json", {"items": []})
    items = auto.get("items", []) if isinstance(auto, dict) else []
    try:
        from utils.dashboard_events import local_code_name_map

        name_map = local_code_name_map()
    except Exception:
        name_map = {}
    rows: list[dict[str, Any]] = []
    for raw in items if isinstance(items, list) else []:
        if not isinstance(raw, dict):
            continue
        try:
            qty = int(raw.get("qty") or 0)
        except (TypeError, ValueError):
            qty = 0
        status = str(raw.get("status") or "")
        if qty <= 0 or status in ("sold", "closed"):
            continue
        code = str(raw.get("stk_cd") or "").strip()
        meta = _meta_for_code(code, meta_map or {})
        strategy = _known_hold_strategy(meta.get("strategy_key"))
        if not strategy:
            strategy = _strategy_from_hold_text(meta.get("primary_cond_name"))
        if not strategy:
            continue
        bought_raw = str(meta.get("bought_date") or "")[:10]
        try:
            bought = date.fromisoformat(bought_raw)
        except ValueError:
            continue
        due, due_reason, _force = evaluate_hold_expiry(meta, today, hhmm)
        if not due:
            continue
        name = _resolve_display_name(code, raw.get("stk_nm"), name_map)
        label = _HOLD_STRATEGY_LABEL.get(strategy, strategy)
        rule = _HOLD_RULE_TEXT.get(strategy, "")
        rows.append(
            {
                "name": name or "-",
                "hold_strategy": label,
                "hold_rule": rule,
                "hold_bdays": count_business_days(bought, today),
                "hold_cdays": max(0, (today - bought).days),
                "hold_verdict": "open_overdue",
                "hold_verdict_label": _HOLD_VERDICT_LABEL["open_overdue"],
                "hold_check": f"{label} 기준({rule})이 지났는데 아직 보유 중입니다.",
                "exit_reason": str(due_reason or ""),
                "qty": qty or None,
                "kind": "open_hold",
            }
        )
    return rows


def _hold_review_summary(closed: list[dict], open_rows: list[dict]) -> dict[str, Any]:
    counts = {"within": 0, "deadline": 0, "expiry": 0, "overdue": 0, "unknown": 0, "open_overdue": 0}
    rows: list[dict] = []
    for item in closed:
        verdict = str(item.get("hold_verdict") or "unknown")
        if verdict in counts:
            counts[verdict] += 1
        rows.append(
            {
                "name": item.get("name") or "-",
                "entry_at": item.get("entry_at") or "",
                "exit_at": item.get("exit_at") or "",
                "hold_strategy": item.get("hold_strategy") or "미지정",
                "hold_rule": item.get("hold_rule") or "",
                "hold_bdays": item.get("hold_bdays"),
                "hold_cdays": item.get("hold_cdays"),
                "hold_verdict": verdict,
                "hold_verdict_label": item.get("hold_verdict_label") or _HOLD_VERDICT_LABEL["unknown"],
                "hold_check": item.get("hold_check") or "",
                "exit_reason": item.get("exit_reason") or "",
                "qty": item.get("qty"),
                "kind": "closed_hold",
            }
        )
    for item in open_rows:
        counts["open_overdue"] += 1
        rows.append(item)
    return {
        "rules": [
            "단타(단기): 당일 15:15까지 청산, 못 팔면 다음 거래일 10:00 강제 청산",
            "역매공파: 최대 5영업일 또는 달력 7일",
            "스윙: 최대 10영업일 또는 달력 14일",
        ],
        "within": counts["within"],
        "deadline": counts["deadline"],
        "expiry": counts["expiry"],
        "overdue": counts["overdue"],
        "unknown": counts["unknown"],
        "open_overdue": counts["open_overdue"],
        "rows": rows,
    }


def _load_hold_sources() -> tuple[dict, list]:
    meta_map: dict = {}
    journal: list = []
    try:
        from trading.condition_strategy import load_position_strategy_meta

        loaded = load_position_strategy_meta()
        if isinstance(loaded, dict):
            meta_map = loaded
    except Exception:
        meta_map = {}
    try:
        from trading.trade_journal import load_journal

        journal = load_journal()
    except Exception:
        journal = []
    return meta_map, journal


_REVIEW_STRATEGY_KO = {
    "auto_buy": "자동 매수",
    "auto buy": "자동 매수",
    "watch_buy": "관심종목 매수",
    "watch buy": "관심종목 매수",
    "panic_buy": "패닉 추매",
    "auto_stop": "자동 청산",
    "auto_stop_followup": "자동 청산 후속",
    "auto_sell": "매도 진단 승인",
    "auto_sell_followup": "매도 진단 후속",
    "telegram_followup": "수동 주문 후속",
    "telegram": "수동 주문",
    "stls_익절": "스탑로스 익절",
    "stls_손절": "스탑로스 손절",
    "trst": "트레일링 스탑",
    "ddcrs": "데드크로스",
    "gdcrs": "골든크로스",
    "jggs": "조건검색 편입",
    "체결보정": "체결 보정",
    "미상": "전략 기록 없음",
}


def review_strategy_label(tag: str) -> str:
    """청산 카드에 보일 전략 이름. 영문 태그·공백 별칭도 한글로 바꾼다."""
    raw = str(tag or "").strip()
    if not raw:
        return ""
    if raw in _REVIEW_STRATEGY_KO:
        return _REVIEW_STRATEGY_KO[raw]
    compact = raw.replace("_", " ").strip().lower()
    for key, label in _REVIEW_STRATEGY_KO.items():
        if key.replace("_", " ").lower() == compact:
            return label
    try:
        from trading.trade_journal import strategy_label

        mapped = strategy_label(raw)
    except Exception:
        mapped = raw
    if mapped in _REVIEW_STRATEGY_KO:
        return _REVIEW_STRATEGY_KO[mapped]
    if mapped and any("가" <= ch <= "힣" for ch in mapped):
        return mapped
    return "기타 전략"


def _trip_exit_detail(trip: Any, *, meta_map: dict | None = None, journal: list | None = None) -> dict[str, Any]:
    """청산 1건 상세 — 종목코드 제외, 사유·MFE/MAE·전략 포함."""
    exit_at = _fmt_trip_ts(getattr(trip, "exit_time", None))
    entry_at = _fmt_trip_ts(getattr(trip, "entry_time", None))
    pnl_pct = _finite_number(getattr(trip, "pnl_pct", 0)) or 0.0
    hold_days = _finite_number(getattr(trip, "hold_days", 0)) or 0.0
    pnl_won = _finite_number(getattr(trip, "pnl", 0)) or 0.0
    entry_price = _finite_number(getattr(trip, "entry_price", 0)) or 0.0
    exit_price = _finite_number(getattr(trip, "exit_price", 0)) or 0.0
    try:
        qty = int(getattr(trip, "qty", 0) or 0)
    except (TypeError, ValueError):
        qty = 0
    cat = str(getattr(trip, "exit_category", "") or "기타")
    reason = str(getattr(trip, "exit_reason", "") or "")
    reason_short = reason.split(" · ")[0][:80] if reason else cat
    reason_full = (reason or cat)[:800]
    entry_reason = str(getattr(trip, "entry_reason", "") or "")[:300]
    entry_strategy_raw = str(getattr(trip, "entry_strategy", "") or "")
    exit_strategy_raw = str(getattr(trip, "exit_strategy", "") or "")
    entry_label = review_strategy_label(entry_strategy_raw)
    exit_label = review_strategy_label(exit_strategy_raw)
    sector = str(getattr(trip, "sector_name", "") or "")
    mfe = getattr(trip, "mfe_pct", None)
    mae = getattr(trip, "mae_pct", None)
    if mfe is None or mae is None:
        try:
            from trading.trade_review import parse_mae_pct, parse_mfe_pct

            if mfe is None:
                mfe = parse_mfe_pct(reason)
            if mae is None:
                mae = parse_mae_pct(reason)
        except Exception:
            pass
    mfe_num = _finite_number(mfe) if mfe is not None else None
    mae_num = _finite_number(mae) if mae is not None else None
    mfe_out = round(mfe_num, 2) if mfe_num is not None else None
    mae_out = round(mae_num, 2) if mae_num is not None else None
    return {
        "name": str(getattr(trip, "name", "") or "-"),
        "entry_at": entry_at,
        "exit_at": exit_at,
        "exit_category": cat,
        "exit_reason": reason_short,
        "exit_reason_full": reason_full,
        "entry_reason": entry_reason,
        "entry_strategy": entry_label,
        "exit_strategy": exit_label,
        "sector_name": sector,
        "mfe_pct": mfe_out,
        "mae_pct": mae_out,
        "entry_price": round(entry_price, 0) if entry_price else None,
        "exit_price": round(exit_price, 0) if exit_price else None,
        "qty": qty or None,
        "pnl_pct": round(pnl_pct, 2),
        "pnl_won": round(pnl_won, 0),
        "hold_days": round(hold_days, 1),
        "result": "profit" if pnl_pct > 0 else ("loss" if pnl_pct < 0 else "flat"),
        "next_action": _closed_trade_next_action(pnl_pct, cat, reason_full or reason_short),
        "kind": "liquidation",
        **_hold_check_for_trip(trip, meta_map=meta_map, journal=journal),
    }


def _closed_trade_next_action(pnl_pct: float, category: str, reason: str) -> str:
    """청산 결과 기준 다음 행동 한 줄."""
    blob = f"{category} {reason}".lower()
    if pnl_pct > 0:
        if "익절" in category or "tp" in blob or "take" in blob:
            return "익절 패턴 유지 — 같은 청산 규칙을 우선 적용하세요."
        if "손절" in category or "stop" in blob:
            return "손절인데 수익 — 청산 규칙·호가 슬리피지를 점검하세요."
        return "수익 청산 — 진입 점수·섹터 조합을 기록해 재사용하세요."
    if pnl_pct < 0:
        if "손절" in category or "stop" in blob or "이탈" in reason:
            return "손절 확정 — 진입 타이밍·R:R을 줄이거나 추격을 낮추세요."
        if "가드" in category or "스킵" in reason or "차단" in reason:
            return "가드/차단 관련 손실 — 해당 가드 조건을 복기하세요."
        return "손실 청산 — 같은 섹터 연속 진입을 피하고 신호 품질을 올리세요."
    return "보합 청산 — 비용·슬리피지만 남았는지 확인하세요."


SOURCE_LABELS: dict[str, str] = {
    "auto_stop": "자동 손절·익절",
    "deferred_sell": "보류 매도",
    "external:삼증": "외부 보유(삼증)",
    "external:한투": "외부 보유(한투)",
    "account": "계좌 보유",
}
STATUS_LABELS: dict[str, str] = {
    "deferred": "매도 보류",
    "external": "외부 보유",
    "waiting": "대기 중",
    "active": "가동 중",
    "inactive": "중지됨",
    "failed": "오류 중단",
    "unknown": "확인 불가",
    "unavailable": "조회 불가",
    "held": "보유",
    "pending": "체결 대기",
    "amended": "정정",
    "cancelled": "가드 취소",
    "cancelled_rr": "손익비 부족 취소",
    "cancelled_stale": "시세 지연 취소",
    "cancelled_vwap": "평균가 이탈 취소",
    "cancelled_safety": "변동성완화(VI)/안전 취소",
    "filled": "체결",
    "exhausted": "한도 초과",
    "reordered": "재주문",
    "reorder_failed": "재주문 실패",
    "session_end": "장 종료",
}
MODE_LABELS: dict[str, str] = {
    "paper": "모의투자",
    "real": "실전투자",
}
PRICE_SOURCE_LABELS: dict[str, str] = {
    "snapshot": "최신 스냅샷",
    "holding_field": "보유장부 기록가",
    "avg_price_fallback": "평단가 대체(시세 없음)",
    "mixed_snapshot_holding": "최신 스냅샷과 보유장부 기록가",
    "mixed_fallback": "일부 평단가 대체(시세 없음)",
    "mixed": "혼합 가격 기준",
}
CAT_LABELS: dict[str, str] = {
    "BUY": "매수",
    "SELL": "매도",
    "STOP": "손절",
    "GUARD": "차단",
}


def _label(mapping: dict[str, str], value: object, fallback: str = "기타 상태") -> str:
    raw = str(value or "").strip()
    if not raw:
        return fallback
    if raw in mapping:
        return mapping[raw]
    if raw.startswith("external:"):
        acct = raw.split(":", 1)[1]
        return f"외부 보유({acct})" if acct else "외부 보유"
    return fallback


def source_label(value: object) -> str:
    return _label(SOURCE_LABELS, value, "기타 출처")


def status_label(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "-"
    return _label(STATUS_LABELS, raw, "기타 상태")


def mode_label(value: object) -> str:
    return _label(MODE_LABELS, value, "기타 모드")


def price_source_label(value: object) -> str:
    return _label(PRICE_SOURCE_LABELS, value, "기타 가격 기준")


def cat_label(value: object) -> str:
    raw = str(value or "").strip().upper()
    return CAT_LABELS.get(raw, "기타")


def format_warning_ko(code: object) -> str:
    text = str(code or "").strip()
    if not text:
        return ""
    parts = []
    for chunk in text.split(";"):
        item = chunk.strip()
        if not item:
            continue
        if item.startswith("missing:"):
            parts.append(f"파일 없음: {item.split(':', 1)[1]}")
        elif item.startswith("corrupt:"):
            parts.append(f"파일 손상: {item.split(':', 1)[1]}")
        elif item == "daily_pnl:empty_trips":
            parts.append("일별 손익: 완료된 매매 기록 없음")
        elif item.startswith("analytics_"):
            mode = item.split(":", 1)[0].replace("analytics_", "", 1)
            parts.append(f"분석 데이터 조회 오류({mode_label(mode)})")
        elif item.startswith("analytics:"):
            parts.append("분석 데이터 조회 오류")
        elif item.startswith("trade_review:"):
            parts.append("매매복기 조회 오류")
        elif item.startswith("advice:"):
            parts.append("조언 기록 조회 오류")
        elif item.startswith("loss_min:"):
            parts.append("손실 복구 계산 오류")
        elif item.startswith("empty:"):
            parts.append(f"파일 비어 있음: {item.split(':', 1)[1]}")
        elif item == "external_snapshot:ledger_empty":
            parts.append("보유 장부가 비어 최근 점검 기록으로 외부 보유를 표시합니다")
        else:
            parts.append(item)
    return "; ".join(parts)


def warning_labels(warnings: list[str] | str) -> list[str]:
    if isinstance(warnings, str):
        items = [part.strip() for part in warnings.split(";") if part.strip()]
    else:
        items = [str(item).strip() for item in warnings if str(item).strip()]
    return [format_warning_ko(item) for item in items]


_DEFER_STATUS_LABELS: dict[str, str] = {
    "executed": "유예 후 실행",
    "escalated_sell": "긴급매도 전환",
    "escalated_drop": "긴급매도 전환",
    "invalidated_rebound": "반등으로 유예 취소",
    "budget_deferred": "매도한도 초과 보류",
    "recheck": "재확인 대기",
    "hold_cancel": "보유로 취소",
}


def defer_status_label(status: str) -> str:
    """유예매도 상태 코드를 사용자용 짧은 라벨로."""
    st = str(status or "").strip()
    return _DEFER_STATUS_LABELS.get(st, "기타 상태" if st else "-")


def _parse_budget_used_need(detail: str) -> tuple[str | None, str | None, str | None]:
    """`budget used=12.3/35% need=8.1%` → (used, cap, need)."""
    import re

    text = str(detail or "")
    m = re.search(
        r"used\s*=\s*([0-9.]+)\s*/\s*([0-9.]+)\s*%?\s*need\s*=\s*([0-9.]+)\s*%?",
        text,
        flags=re.I,
    )
    if m:
        return m.group(1), m.group(2), m.group(3)
    m2 = re.search(
        r"상한\s*([0-9.]+)\s*%\s*중\s*([0-9.]+)\s*%\s*사용.*?필요\s*([0-9.]+)\s*%",
        text,
    )
    if m2:
        return m2.group(2), m2.group(1), m2.group(3)
    return None, None, None


def _defer_reason_ko(reason: str) -> str:
    raw = str(reason or "").strip()
    return {
        "trailing": "추적 손절",
        "hard_stop": "절대 손절",
        "soft_exit_escalate": "긴급 손절",
        "rebalance": "리밸런싱",
        "take_profit": "익절",
    }.get(raw, raw)


def _defer_priority_ko(priority: str) -> str:
    raw = str(priority or "").strip()
    return {
        "P0": "긴급(손절 우선)",
        "P0_EMERGENCY": "긴급(손절 우선)",
        "P1_NORMAL": "일반 매도",
        "P2_REBALANCE": "리밸런싱(후순위)",
    }.get(raw, raw)


def defer_reason_detail(row: dict[str, Any]) -> str:
    """유예매도 1건 사유를 사람이 읽기 쉬운 여러 줄로."""
    st = str(row.get("status") or "")
    lines: list[str] = []
    label = defer_status_label(st)
    if st == "budget_deferred":
        lines.append(
            f"[{label}] 예수금 부족이 아닙니다. "
            "한 회차에 팔 수 있는 매도 비중(평가금 대비 상한)을 넘어서 "
            "긴급도가 낮은 매도를 이번엔 미뤄 둔 상태입니다."
        )
        used, cap, need = _parse_budget_used_need(str(row.get("detail") or ""))
        if used and cap and need:
            lines.append(
                f"· 매도 상한 {cap}% 중 이미 {used}% 사용 · 이 종목에 추가로 {need}% 필요 → 상한 초과로 보류"
            )
        blocked = row.get("budget_blocked_krw")
        try:
            if blocked is not None and float(blocked) > 0:
                lines.append(f"· 보류된 매도 예상금액: 약 {float(blocked):,.0f}원")
        except (TypeError, ValueError):
            pass
        pri = str(row.get("priority") or "").strip()
        if pri:
            lines.append(f"· 우선순위: {_defer_priority_ko(pri)}")
        reason = str(row.get("reason") or "").strip()
        if reason:
            lines.append(f"· 매도 유형/태그: {_defer_reason_ko(reason)}")
        detail = str(row.get("detail") or "").strip()
        if detail and "used=" not in detail and "상한" not in detail:
            lines.append(f"· 기록: {detail}")
        cvp = row.get("close_vs_plan_pct")
        try:
            if cvp is not None:
                lines.append(f"· 계획가 대비 종가/현재: {float(cvp):+.2f}%")
        except (TypeError, ValueError):
            pass
        return "\n".join(lines)
    if st == "invalidated_rebound":
        lines.append(f"[{label}] 장 개시 후 가격이 반등해 유예해 둔 매도가 취소되었습니다.")
    elif st in ("escalated_sell", "escalated_drop"):
        lines.append(f"[{label}] 갭·추가 하락으로 유예 대신 즉시 긴급 매도로 올렸습니다.")
    elif st == "executed":
        lines.append(f"[{label}] 유예 후 재검증을 통과해 매도를 실행했습니다.")
    else:
        lines.append(f"[{label}] 유예매도 판정 기록입니다.")
    reason = str(row.get("reason") or "").strip()
    detail = str(row.get("detail") or "").strip()
    if reason:
        lines.append(f"· 사유: {_defer_reason_ko(reason)}")
    if detail:
        lines.append(f"· 상세: {detail}")
    cvp = row.get("close_vs_plan_pct")
    try:
        if cvp is not None:
            lines.append(f"· 계획가 대비: {float(cvp):+.2f}%")
    except (TypeError, ValueError):
        pass
    pri = str(row.get("priority") or "").strip()
    if pri:
        lines.append(f"· 우선순위: {_defer_priority_ko(pri)}")
    return "\n".join(lines)


def _followup_next_action(kind: str, status: str, row: dict[str, Any]) -> str:
    """추격·재주문·유예 판정별 다음 행동."""
    st = str(status or "")
    if kind == "buy":
        if st == "cancelled_rr":
            return "R:R 부족으로 추격 취소 — 신호 직후 진입하거나 추격 한도를 낮추세요."
        if st == "cancelled_stale":
            return "신호 노후화로 취소 — 다음엔 더 빨리 판단하세요."
        if st in ("cancelled_vwap", "cancelled_safety", "cancelled"):
            return "가드 취소 — 해당 가드가 과한지 이벤트 피드에서 사유를 확인하세요."
        if st == "amended":
            chase = row.get("chase_pct")
            try:
                if chase is not None and float(chase) >= 1.0:
                    return "높은 추격 정정 — 괴리가 큰 종목은 패스하는 편이 낫습니다."
            except (TypeError, ValueError):
                pass
            return "추격 정정 성공 — 체결 후 손익을 청산 복기에서 확인하세요."
        if st == "filled":
            return "추격 없이 체결 — 양호. 청산 결과를 함께 보세요."
        if st == "exhausted":
            return "추격 한도 초과 — 미체결로 끝남. 재진입 여부를 판단하세요."
    if kind == "sell":
        if st == "reorder_failed":
            return "매도 재주문 실패 — 호가·잔량을 확인하고 수동 매도를 검토하세요."
        if st == "reordered":
            return "재주문 실행 — 체결 여부를 피드에서 확인하세요."
        if st == "exhausted":
            return "재주문 한도 초과 — 잔여 수량을 장중에 직접 처리하세요."
        if st == "filled":
            return "매도 체결 — 실현 손익을 청산 복기에서 확인하세요."
        if st == "session_end":
            return "장종료로 미체결 — 익일 시초 대응을 준비하세요."
    if kind == "defer":
        if st == "invalidated_rebound":
            return "반등으로 유예 매도가 취소됨 — 손절·목표가 계획을 다시 세우세요."
        if st in ("escalated_sell", "escalated_drop"):
            return "긴급 매도로 전환됨 — 체결·슬리피지를 확인하세요."
        if st == "executed":
            return "유예 후 매도 실행됨 — 계획가 대비 괴리를 확인하세요."
        if st == "budget_deferred":
            blocked = row.get("budget_blocked_krw")
            amt = ""
            try:
                if blocked is not None and float(blocked) > 0:
                    amt = f" (약 {float(blocked):,.0f}원)"
            except (TypeError, ValueError):
                pass
            return (
                f"매도 비중 상한에 걸려 보류됨{amt} — "
                "긴급(손절) 매도가 먼저 나가고, 남은 물량은 다음 회차·장중에 다시 검토하세요. "
                "예수금이 아니라 ‘한 번에 팔 수 있는 비중’ 한도입니다."
            )
    return "판정 기록 — 같은 패턴이 반복되면 설정을 조정하세요."


def _collect_analytics_trips(days: int) -> tuple[list[Any], list[str], dict[str, int]]:
    """paper+real 청산 트립을 모아 일별 손익이 한쪽 모드만 비어도 채워지게 한다."""
    from trading.trade_review import review_trades

    warnings: list[str] = []
    trips: list[Any] = []
    mode_counts: dict[str, int] = {"paper": 0, "real": 0}
    seen: set[tuple] = set()
    days = max(1, min(int(days or 30), 90))
    for mode in ("paper", "real"):
        try:
            review = review_trades(days=days, mode_tag=mode)
            mode_trips = getattr(review, "trips", None) or []
            mode_counts[mode] = len(mode_trips)
            for t in mode_trips:
                exit_t = getattr(t, "exit_time", None)
                key = (
                    str(getattr(t, "name", "") or ""),
                    exit_t.isoformat(timespec="seconds") if isinstance(exit_t, datetime) else str(exit_t),
                    int(getattr(t, "qty", 0) or 0),
                    float(getattr(t, "entry_price", 0) or 0),
                    float(getattr(t, "exit_price", 0) or 0),
                )
                if key in seen:
                    continue
                seen.add(key)
                trips.append(t)
        except Exception as exc:
            warnings.append(f"analytics_{mode}:{type(exc).__name__}")
            mode_counts[mode] = -1
    return trips, warnings, mode_counts


def load_analytics(*, days: int = 30) -> dict:
    warnings: list[str] = []
    daily: list[dict] = []
    win_rate = None
    payoff = None
    profit_factor = None
    total_pnl = None
    n_trips = 0
    guard_reasons: list[dict] = []
    liquidation_reasons: list[dict] = []
    exit_details: list[dict] = []
    mode_counts: dict[str, int] = {"paper": 0, "real": 0}
    try:
        from trading.trade_review import trip_stats

        trips, trip_warnings, mode_counts = _collect_analytics_trips(days)
        warnings.extend(trip_warnings)
        stats = trip_stats(trips) if trips else None
        n_trips = int(getattr(stats, "n", 0) or 0) if stats else len(trips)
        win_rate = getattr(stats, "win_rate", None) if stats else None
        payoff = getattr(stats, "payoff", None) if stats else None
        profit_factor = getattr(stats, "profit_factor", None) if stats else None
        total_pnl = getattr(stats, "total_pnl", None) if stats else None
        by_day: dict[str, float] = {}
        for t in trips:
            try:
                exit_t = getattr(t, "exit_time", None) or getattr(t, "exit_at", None)
                if isinstance(exit_t, datetime):
                    # KST 기준 일자로 묶어 서버 UTC date.today 와 어긋나지 않게
                    if exit_t.tzinfo is None:
                        key = exit_t.strftime("%Y-%m-%d")
                    else:
                        key = exit_t.astimezone(_KST).strftime("%Y-%m-%d")
                else:
                    key = str(exit_t)[:10]
                if len(key) < 8 or key.startswith("None"):
                    continue
                from utils.krx_calendar import is_krx_trading_day

                try:
                    exit_day = datetime.strptime(key[:10], "%Y-%m-%d").date()
                except ValueError:
                    continue
                if not is_krx_trading_day(exit_day):
                    continue
                try:
                    pnl = float(getattr(t, "pnl", 0) or 0)
                except Exception:
                    # pnl property 실패 시 대략 손익으로라도 일별 시리즈 유지
                    pnl = float(getattr(t, "exit_price", 0) or 0) * float(
                        getattr(t, "qty", 0) or 0
                    ) - float(getattr(t, "entry_price", 0) or 0) * float(getattr(t, "qty", 0) or 0)
                by_day[key] = by_day.get(key, 0.0) + pnl
            except (TypeError, ValueError):
                continue
        cum = 0.0
        for day in sorted(by_day):
            cum += by_day[day]
            daily.append({"date": day, "pnl": round(by_day[day], 0), "cum_pnl": round(cum, 0)})
        if stats is None and trips:
            try:
                total_pnl = round(sum(by_day.values()), 0)
            except Exception:
                pass
        reason_counts: dict[str, int] = {}
        for t in trips:
            cat = str(getattr(t, "exit_category", "") or getattr(t, "exit_reason", "") or "기타")
            cat = review_strategy_label(cat) or cat
            reason_counts[cat] = reason_counts.get(cat, 0) + 1
        liquidation_reasons = [
            {"reason": k, "count": v, "kind": "liquidation"}
            for k, v in sorted(reason_counts.items(), key=lambda x: -x[1])[:12]
        ]
        guard_reasons = list(liquidation_reasons)

        def _exit_sort_key(t: Any) -> datetime:
            et = getattr(t, "exit_time", None)
            if isinstance(et, datetime):
                return et.replace(tzinfo=None) if et.tzinfo else et
            return datetime.min

        # 최근 청산 상세 (최신순)
        sorted_trips = sorted(trips, key=_exit_sort_key, reverse=True)
        hold_meta, hold_journal = _load_hold_sources()
        exit_details = [
            _trip_exit_detail(t, meta_map=hold_meta, journal=hold_journal) for t in sorted_trips[:20]
        ]
    except Exception as exc:
        warnings.append(f"analytics:{type(exc).__name__}")

    # Supplement guard skips from recent dashboard events (counts + event bodies)
    guard_skips: list[dict] = []
    guard_events: list[dict] = []
    try:
        from utils.dashboard_events import load_dashboard_events

        skip_counts: dict[str, int] = {}
        skip_samples: dict[str, str] = {}
        for ev in load_dashboard_events(limit=300):
            body = str(ev.get("body") or "")
            title = str(ev.get("title") or "")
            if "변경이력" in title or "변경이력" in body:
                continue
            blob = f"{title}\n{body}"
            if "스킵" in blob or "차단" in blob or "HALT" in blob or "보류" in blob or "가드" in blob:
                key = title[:80] or "스킵/차단"
                skip_counts[key] = skip_counts.get(key, 0) + 1
                if key not in skip_samples and body.strip():
                    skip_samples[key] = body.strip()[:600]
                if len(guard_events) < 40:
                    guard_events.append(
                        {
                            "ts": str(ev.get("ts") or "")[:19],
                            "category": str(ev.get("category") or ""),
                            "title": title[:160] or key,
                            "body": body.strip()[:1200],
                            "kind": "guard",
                            "names": list(ev.get("names") or [])[:6],
                        }
                    )
        for k, v in sorted(skip_counts.items(), key=lambda x: -x[1])[:10]:
            item = {
                "reason": k,
                "count": v,
                "kind": "guard",
                "sample_body": skip_samples.get(k, ""),
            }
            guard_skips.append(item)
            guard_reasons.append(item)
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
            "mode_trip_counts": mode_counts,
            "guard_reasons": guard_reasons[:18],
            "liquidation_reasons": liquidation_reasons[:12],
            "guard_skips": guard_skips[:10],
            "exit_details": exit_details,
            "guard_events": guard_events,
            "data_warning": "; ".join(warnings) if warnings else "",
            "warning_labels": warning_labels(warnings),
            "mode_labels": {key: mode_label(key) for key in mode_counts},
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
        }
    )


def _slim_review_row(row: dict, *, keep: tuple[str, ...]) -> dict:
    """대시보드용 — 종목코드·시크릿 제외, 표시 필드만."""
    out: dict[str, Any] = {}
    for key in keep:
        if key in row and key not in ("code", "stk_cd", "ticker"):
            out[key] = json_safe(row.get(key))
    # 종목명은 name 우선
    name = row.get("name") or row.get("stk_nm") or ""
    if name:
        out["name"] = str(name)
    return out


def load_trade_review(*, days: int = 7) -> dict:
    """매수 추격·매도 재주문·유예매도 + 청산 손익 복기 스냅샷 (웹 대시보드용)."""
    days = max(1, min(int(days or 7), 60))
    warnings: list[str] = []
    buy: dict[str, Any] = {}
    sell: dict[str, Any] = {}
    deferred: dict[str, Any] = {}
    lines: list[str] = []
    closed_trades: list[dict] = []
    lessons: list[str] = []

    try:
        from trading.trade_review import (
            format_deferred_sell_review_block,
            format_followup_review_block,
            review_trades,
            summarize_buy_followup_outcomes,
            summarize_deferred_sell_outcomes,
            summarize_sell_followup_outcomes,
            trip_stats,
        )
    except Exception as exc:
        warnings.append(f"trade_review:{type(exc).__name__}")
        format_deferred_sell_review_block = None  # type: ignore[assignment]
        format_followup_review_block = None  # type: ignore[assignment]
        review_trades = None  # type: ignore[assignment]
        summarize_buy_followup_outcomes = None  # type: ignore[assignment]
        summarize_deferred_sell_outcomes = None  # type: ignore[assignment]
        summarize_sell_followup_outcomes = None  # type: ignore[assignment]
        trip_stats = None  # type: ignore[assignment]

    def _load_summary(label: str, loader_fn: Any) -> dict:
        if loader_fn is None:
            return {"total": 0, "records": []}
        try:
            raw = loader_fn(days=days)
        except Exception as exc:
            warnings.append(f"trade_review:{label}:{type(exc).__name__}")
            return {"total": 0, "records": []}
        return raw if isinstance(raw, dict) else {"total": 0, "records": []}

    buy_raw = _load_summary("buy", summarize_buy_followup_outcomes)
    sell_raw = _load_summary("sell", summarize_sell_followup_outcomes)
    deferred_raw = _load_summary("defer", summarize_deferred_sell_outcomes)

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
        "reason",
        "priority",
        "budget_blocked_krw",
    )

    def _pack(summary: dict, keep: tuple[str, ...], kind: str, limit: int = 500) -> dict:
        records = []
        for r in summary.get("records") or []:
            if not isinstance(r, dict):
                continue
            try:
                slim = _slim_review_row(r, keep=keep)
                st = str(r.get("status") or "")
                slim["next_action"] = _followup_next_action(kind, st, r)
                slim["status_label"] = defer_status_label(st) if kind == "defer" else status_label(st)
                if kind == "defer":
                    slim["reason_detail"] = defer_reason_detail(r)
                records.append(slim)
            except Exception:
                continue
        out = {k: json_safe(v) for k, v in summary.items() if k != "records"}
        out["records"] = list(reversed(records[-limit:]))
        return out

    try:
        buy = _pack(buy_raw, buy_keep, "buy")
    except Exception as exc:
        warnings.append(f"trade_review:buy:{type(exc).__name__}")
        buy = {"total": 0, "records": []}
    try:
        sell = _pack(sell_raw, sell_keep, "sell")
    except Exception as exc:
        warnings.append(f"trade_review:sell:{type(exc).__name__}")
        sell = {"total": 0, "records": []}
    try:
        deferred = _pack(deferred_raw, defer_keep, "defer")
    except Exception as exc:
        warnings.append(f"trade_review:defer:{type(exc).__name__}")
        deferred = {"total": 0, "records": []}

    try:
        if format_followup_review_block is not None:
            lines = format_followup_review_block(
                days=days, buy_summary=buy_raw, sell_summary=sell_raw
            )
        if format_deferred_sell_review_block is not None:
            lines = list(lines) + format_deferred_sell_review_block(deferred_raw, days=days)
    except Exception as exc:
        warnings.append(f"trade_review:summary:{type(exc).__name__}")

    trips: list[Any] = []
    try:
        if review_trades is not None:
            review = review_trades(days=days)
            trips = list(getattr(review, "trips", None) or [])

            def _exit_sort_key(t: Any) -> datetime:
                et = getattr(t, "exit_time", None)
                if isinstance(et, datetime):
                    return et.replace(tzinfo=None) if et.tzinfo else et
                return datetime.min

            sorted_trips = sorted(trips, key=_exit_sort_key, reverse=True)
            closed_trades = []
            hold_meta, hold_journal = _load_hold_sources()
            for trip in sorted_trips[:500]:
                try:
                    closed_trades.append(
                        _trip_exit_detail(trip, meta_map=hold_meta, journal=hold_journal)
                    )
                except Exception:
                    continue
    except Exception as exc:
        warnings.append(f"trade_review:closed:{type(exc).__name__}")
        trips = []

    stats = None
    try:
        if trip_stats is not None and trips:
            stats = trip_stats(trips)
    except Exception:
        stats = None
    if stats and int(getattr(stats, "n", 0) or 0) > 0:
        wr = _finite_number(getattr(stats, "win_rate", None))
        avg = _finite_number(getattr(stats, "avg_pct", None))
        lessons.append(
            f"최근 {days}일 청산 {stats.n}건"
            + (f" · 승률 {wr:.0f}%" if wr is not None else "")
            + (f" · 평균 {avg:+.2f}%" if avg is not None else "")
        )
    if closed_trades:
        wins = sum(1 for t in closed_trades if t.get("result") == "profit")
        losses = sum(1 for t in closed_trades if t.get("result") == "loss")
        if not stats:
            lessons.append(f"최근 {days}일 청산 {len(closed_trades)}건 (수익 {wins} · 손실 {losses})")
        if losses > wins:
            lessons.append("손실 건이 더 많습니다. 손절·추격 가드를 우선 점검하세요.")
        elif wins > losses:
            lessons.append("수익 건이 우세합니다. 익절 사유 패턴을 유지하세요.")
    if int(buy.get("cancelled") or 0) > 0:
        lessons.append(
            f"매수 추격 가드취소 {buy.get('cancelled')}건 — R:R·노후화·VWAP 사유를 카드에서 확인하세요."
        )
    if int(sell.get("reorder_failed") or 0) > 0:
        lessons.append("매도 재주문 실패가 있습니다. 미체결 잔량을 수동 확인하세요.")
    if int(deferred.get("invalidated_rebound") or 0) > 0:
        lessons.append("유예매도 반등무효가 있습니다. 손절 계획을 다시 세우세요.")
    hold_review = {
        "rules": [],
        "within": 0,
        "deadline": 0,
        "expiry": 0,
        "overdue": 0,
        "unknown": 0,
        "open_overdue": 0,
        "sell_failed": 0,
        "failures": [],
        "rows": [],
    }
    try:
        hold_meta, _hold_journal = _load_hold_sources()
        open_rows = _open_hold_checks(hold_meta)
        hold_review = _hold_review_summary(closed_trades, open_rows)
        from trading.hold_expiry_log import attach_followups, load_hold_sells, public_failure_rows

        sell_rows = load_hold_sells()
        failures = public_failure_rows(sell_rows, days=days, now=_dashboard_now())
        fills = []
        try:
            fills = load_recent_trade_fills(days=max(days, 7))
        except Exception:
            fills = []
        holdings = []
        auto, _warn = _safe_json(_DATA / "auto_stops.json", {"items": []})
        items = auto.get("items", []) if isinstance(auto, dict) else []
        try:
            from utils.dashboard_events import local_code_name_map

            name_map = local_code_name_map()
        except Exception:
            name_map = {}
        for raw in items if isinstance(items, list) else []:
            if not isinstance(raw, dict):
                continue
            try:
                qty = int(raw.get("qty") or 0)
            except (TypeError, ValueError):
                qty = 0
            status = str(raw.get("status") or "")
            if qty <= 0 or status in ("sold", "closed"):
                continue
            code = str(raw.get("stk_cd") or "").strip()
            holdings.append(
                {
                    "code": code,
                    "name": _resolve_display_name(code, raw.get("stk_nm"), name_map),
                    "qty": qty,
                }
            )
        failures = attach_followups(failures, fills=fills, holdings=holdings, attempts=sell_rows)
        hold_review["failures"] = failures
        hold_review["sell_failed"] = len(failures)
        hold_review["follow_cleared"] = sum(1 for row in failures if row.get("follow_status") == "cleared")
        hold_review["follow_partial"] = sum(1 for row in failures if row.get("follow_status") == "partial")
        hold_review["follow_held"] = sum(1 for row in failures if row.get("follow_status") == "still_held")
    except Exception as exc:
        warnings.append(f"trade_review:hold:{type(exc).__name__}")
    if int(hold_review.get("overdue") or 0) > 0:
        lessons.append(
            f"보유 기한이 지난 뒤 매도 {hold_review.get('overdue')}건 — 단타·스윙 청산 시각을 보유기간 점검에서 확인하세요."
        )
    if int(hold_review.get("open_overdue") or 0) > 0:
        lessons.append(
            f"보유 기한이 지났는데 아직 남은 종목 {hold_review.get('open_overdue')}건 — 만기 청산이 빠졌는지 확인하세요."
        )
    if int(hold_review.get("sell_failed") or 0) > 0:
        lessons.insert(
            0,
            f"보유기간 매도 실패 {hold_review.get('sell_failed')}건 — 실패 뒤 전량 매도 {hold_review.get('follow_cleared') or 0} · 일부 매도 {hold_review.get('follow_partial') or 0} · 아직 보유 {hold_review.get('follow_held') or 0}. 종목 카드에서 이후 체결을 확인하세요.",
        )
    if not lessons:
        lessons.append("아직 복기할 청산·추격 기록이 적습니다. 기간을 늘리거나 sync 후 다시 보세요.")

    guide = (
        "매매복기는 ‘끝난 매매의 손익’과 ‘추격·재주문·유예가 잘 됐는지’를 보는 화면입니다. "
        "보유기간 점검에서는 단타(단기)·역매공파·스윙 기준에 맞춰 팔렸는지, 매도가 실패했으면 그 사유와 이후 처리 내역을 봅니다. "
        "수익이면 같은 패턴을 유지하고, 손실·가드취소면 아래 다음 행동 안내를 따라 조정하세요."
    )

    return json_safe(
        scrub_secrets(
            {
                "days": days,
                "guide": guide,
                "lessons": lessons[:8],
                "closed_trades": closed_trades,
                "hold_review": hold_review,
                "buy": buy,
                "sell": sell,
                "deferred": deferred,
                "summary_lines": lines,
                "data_warning": "; ".join(warnings) if warnings else "",
                "warning_labels": warning_labels(warnings),
                "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
            }
        )
    )


_EXTERNAL_SNAPSHOTS = _ROOT / "logs" / "review" / "external_snapshots.jsonl"
_EXT_CACHE: dict[str, Any] = {"key": None, "at": 0.0, "payload": None}
_KNOWN_EXTERNAL = ("삼증", "한투")
_ETF_PREFIXES = (
    "TIGER",
    "KODEX",
    "ACE",
    "SOL",
    "PLUS",
    "KOSEF",
    "HANARO",
    "KBSTAR",
    "ARIRANG",
    "TIMEFOLIO",
    "RISE",
)
_NAME_PREFIXES = _ETF_PREFIXES


def short_holding_name(name: str) -> str:
    """차트·표에 쓰는 5자 이내 짧은 종목명."""
    text = str(name or "").strip()
    upper = text.upper()
    for prefix in _NAME_PREFIXES:
        if upper.startswith(prefix):
            text = text[len(prefix) :].strip()
            break
    text = text.replace("(합성)", "").replace("(H)", "").strip()
    if "KOFR" in text.upper() or "금리액티브" in text:
        return "KOFR"
    if not text:
        return "-"
    return text if len(text) <= 5 else text[:5]


def _local_sector_by_code() -> dict[str, str]:
    """브로커 호출 없이 저장된 종목목록·업종 보정만 읽는다. 캐시 기한은 보지 않는다."""
    out: dict[str, str] = {}
    raw, _warn = _safe_json(_DATA / "stock_name_index.json", {})
    entries = raw.get("entries") if isinstance(raw, dict) else None
    if isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or item.get("stk_cd") or "").strip()
            code = code.zfill(6) if code.isdigit() else code
            sector = str(item.get("sector") or "").strip()
            if code and sector:
                out[code] = sector
    overrides, _ow = _safe_json(_DATA / "sector_map.json", {})
    raw_over = overrides.get("overrides") if isinstance(overrides, dict) else None
    if isinstance(raw_over, dict):
        for code, sector in raw_over.items():
            key = str(code or "").strip()
            key = key.zfill(6) if key.isdigit() else key
            label = str(sector or "").strip()
            if key and label:
                out[key] = label
    return out


def _etf_theme_sector(name: str) -> str:
    """ETF 이름에서 추종 섹터를 고른다. 맞는 말이 없으면 ETF로 묶지 않고 상품 주제를 쓴다."""
    text = str(name or "").strip()
    upper = text.upper()
    rules = (
        ("금리", ("KOFR", "금리")),
        ("채권", ("국채", "미국채", "채권", "회사채")),
        ("원자력", ("원자력", "SMR")),
        ("2차전지", ("2차전지", "이차전지")),
        ("신재생", ("신재생",)),
        ("반도체", ("반도체",)),
        ("바이오", ("바이오",)),
        ("방산", ("방산",)),
        ("조선", ("조선",)),
        ("은행", ("은행",)),
        ("전력설비", ("전력",)),
        ("은", ("은선물", "은현물")),
        ("금", ("금현물", "금선물", "KRX금")),
        ("배당", ("고배당", "배당")),
        ("IT", ("코스닥150IT", "코스닥 IT")),
        ("코스닥", ("코스닥",)),
    )
    for label, keys in rules:
        if any(key.upper() in upper or key in text for key in keys):
            return label
    cleaned = text
    for prefix in _ETF_PREFIXES:
        if upper.startswith(prefix):
            cleaned = text[len(prefix) :].strip()
            break
    cleaned = cleaned.replace("(합성)", "").replace("(H)", "").strip()
    return cleaned or "기타"


def _looks_like_etf(code: str, name: str) -> bool:
    upper = str(name or "").strip().upper()
    if not (len(code) == 6 and code.isdigit()):
        return True
    return any(upper.startswith(prefix) for prefix in _ETF_PREFIXES)


def _holding_sector(code: str, name: str, explicit: str, sector_by_code: dict[str, str]) -> str:
    if explicit and explicit != "ETF":
        return explicit
    hit = str(sector_by_code.get(code) or "").strip()
    if hit and hit != "ETF":
        return hit
    if _looks_like_etf(code, name) or explicit == "ETF" or hit == "ETF":
        return _etf_theme_sector(name)
    return "미분류"


def breakeven_gain_needed_pct(return_pct: float | None) -> float | None:
    """손실 종목이 원금을 회복하려면 필요한 상승률. 수익·보합은 0, -100% 이하는 None."""
    try:
        ret = float(return_pct)
    except (TypeError, ValueError):
        return None
    if ret != ret:
        return None
    if ret >= 0:
        return 0.0
    if ret <= -100:
        return None
    return round(((1.0 / (1.0 + ret / 100.0)) - 1.0) * 100.0, 1)


def _fee_tax_pct() -> float:
    try:
        from utils.settings import get_portfolio_advisor

        cfg = get_portfolio_advisor()
        return float(cfg.get("offset_fee_tax_pct", 0.23) or 0.23)
    except Exception:
        return 0.23


def _cache_ttl_sec() -> float:
    try:
        from utils.settings import get_portfolio_advisor

        ttl = float(get_portfolio_advisor().get("dashboard_external_cache_ttl_sec", 12) or 12)
    except Exception:
        ttl = 12.0
    return max(1.0, min(60.0, ttl))


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _read_jsonl_rows(path: Path) -> tuple[list[dict], str | None]:
    if not path.is_file():
        return [], None
    rows: list[dict] = []
    bad = False
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return [], f"corrupt:{path.name}"
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            bad = True
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows, ("corrupt:" + path.name if bad and not rows else None)


def _latest_snapshots(rows: list[dict]) -> dict[tuple[str, str], dict]:
    latest: dict[tuple[str, str], dict] = {}
    for row in rows:
        account = str(row.get("account") or "")
        raw_code = str(row.get("code") or "")
        code = raw_code.zfill(6) if raw_code.isdigit() else raw_code
        if not account or not code:
            continue
        key = (account, code)
        prev = latest.get(key)
        if prev is None or str(row.get("ts") or "") >= str(prev.get("ts") or ""):
            latest[key] = row
    return latest


def _snapshot_code(row: dict) -> str:
    raw_code = str(row.get("code") or "")
    return raw_code.zfill(6) if raw_code.isdigit() else raw_code


def _latest_snapshot_by_code(rows: list[dict]) -> dict[str, dict]:
    """같은 종목의 가장 최근 시세. 계좌 스냅샷이 비어도 다른 계좌 조회가를 쓴다."""
    latest: dict[str, dict] = {}
    for row in rows:
        code = _snapshot_code(row)
        if not code or _num(row.get("price")) <= 0:
            continue
        prev = latest.get(code)
        if prev is None or str(row.get("ts") or "") >= str(prev.get("ts") or ""):
            latest[code] = row
    return latest


def _newer_snapshot(left: dict | None, right: dict | None) -> dict | None:
    priced = [row for row in (left, right) if isinstance(row, dict) and _num(row.get("price")) > 0]
    if not priced:
        return None
    return max(priced, key=lambda row: str(row.get("ts") or ""))


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        out = float(value)
        if out != out:
            return default
        return out
    except (TypeError, ValueError):
        return default


def _advice_rows(account: str, warnings: list[str]) -> list[dict]:
    try:
        from trading.advisor_memory import history_path, load_account_history
        from trading.loss_min_planner import PLAYBOOK_LABELS
    except Exception as exc:
        warnings.append(f"advice:{type(exc).__name__}")
        return []
    path = history_path()
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8")
        if raw.strip():
            json.loads(raw)
    except (OSError, json.JSONDecodeError):
        warnings.append(f"corrupt:{path.name}")
        return []
    try:
        rows = load_account_history(account)
    except Exception as exc:
        warnings.append(f"advice:{type(exc).__name__}")
        return []
    out = []
    prev = None
    for row in rows[-5:]:
        playbook = str(row.get("playbook") or "")
        bullets = [str(b) for b in (row.get("bullets") or []) if str(b).strip()]
        delta = ""
        if prev is not None:
            prev_bullets = [str(b) for b in (prev.get("bullets") or [])]
            same = bullets == prev_bullets and playbook == str(prev.get("playbook") or "")
            delta = "직전 조언과 동일" if same else "직전 조언과 플레이북 또는 요약이 달라짐"
        out.append(
            {
                "ts": str(row.get("ts") or ""),
                "playbook": playbook,
                "playbook_label": PLAYBOOK_LABELS.get(playbook, playbook),
                "bullets": bullets,
                "delta_summary": delta,
            }
        )
        prev = row
    return out


def load_external_accounts_analysis(account: str = "all") -> dict:
    """외부 계좌 분석. 로컬 JSON/스냅샷만 읽고 증권사 REST는 호출하지 않는다."""
    selected = str(account or "all").strip() or "all"
    warnings: list[str] = []
    accounts_path = _DATA / "external_accounts.json"
    raw, warn = _safe_json(accounts_path, {"accounts": {}})
    if warn:
        warnings.append(warn)
    accounts_map = raw.get("accounts", {}) if isinstance(raw, dict) else {}
    if not isinstance(accounts_map, dict):
        accounts_map = {}
        warnings.append("corrupt:external_accounts.json")
    names = [str(k) for k in accounts_map.keys()]
    for known in _KNOWN_EXTERNAL:
        if known not in names:
            names.append(known)
    if selected != "all" and selected not in names:
        selected = "all"

    try:
        from trading.advisor_memory import history_path

        hist_path = history_path()
    except Exception:
        hist_path = _DATA / "external_advice_history.json"
    cache_key = (
        selected,
        _mtime(accounts_path),
        _mtime(_EXTERNAL_SNAPSHOTS),
        _mtime(hist_path),
        _mtime(_DATA / "stock_name_index.json"),
        _mtime(_DATA / "sector_map.json"),
    )
    now = time.monotonic()
    if (
        _EXT_CACHE.get("key") == cache_key
        and isinstance(_EXT_CACHE.get("payload"), dict)
        and now - float(_EXT_CACHE.get("at") or 0) < _cache_ttl_sec()
    ):
        return json.loads(json.dumps(_EXT_CACHE["payload"]))

    snaps, snap_warn = _read_jsonl_rows(_EXTERNAL_SNAPSHOTS)
    if snap_warn:
        warnings.append(snap_warn)
    latest = _latest_snapshots(snaps)
    latest_by_code = _latest_snapshot_by_code(snaps)

    holdings: list[dict] = []
    sources: set[str] = set()
    as_of_candidates: list[str] = []
    fee = _fee_tax_pct()
    sector_by_code = _local_sector_by_code()
    recovered_rows = _snapshot_holdings_for_empty_ledger(accounts_map)
    recovered_by_account: dict[str, list[dict]] = {}
    for row in recovered_rows:
        recovered_by_account.setdefault(str(row.get("account") or ""), []).append(row)
    recovered_for_view = (
        recovered_rows
        if selected == "all"
        else [row for row in recovered_rows if str(row.get("account") or "") == selected]
    )
    if recovered_for_view:
        warnings.append("external_snapshot:ledger_empty")
    if recovered_rows and "missing:external_accounts.json" in warnings:
        warnings = [item for item in warnings if item != "missing:external_accounts.json"]
    analysis_accounts = dict(accounts_map)
    for acct_name, rows in recovered_by_account.items():
        if acct_name and acct_name not in analysis_accounts:
            analysis_accounts[acct_name] = {"holdings": rows}
        elif acct_name and _ledger_holding_count(analysis_accounts.get(acct_name)) == 0:
            prev = analysis_accounts.get(acct_name) if isinstance(analysis_accounts.get(acct_name), dict) else {}
            merged = dict(prev)
            merged["holdings"] = rows
            analysis_accounts[acct_name] = merged
    for acct_name, acct in analysis_accounts.items():
        if selected != "all" and str(acct_name) != selected:
            continue
        if not isinstance(acct, dict):
            continue
        for h in acct.get("holdings") or []:
            if not isinstance(h, dict):
                continue
            try:
                code = str(h.get("code") or "").strip()
                code_key = code.zfill(6) if code.isdigit() else code
                qty = int(_num(h.get("qty")))
                avg = _num(h.get("avg_price"))
                if qty <= 0 or avg <= 0:
                    continue
                snap = latest.get((str(acct_name), code_key))
                price_snap = _newer_snapshot(snap, latest_by_code.get(code_key))
                price = 0.0
                source = "avg_price_fallback"
                sector = str(h.get("sector") or "")
                score = h.get("score", h.get("total_score"))
                action_kind = str(h.get("action_kind") or "")
                rebound = h.get("rebound_target_price")
                floor = h.get("final_floor_price")
                if price_snap:
                    price = _num(price_snap.get("price"))
                    source = "snapshot"
                    if price_snap.get("ts"):
                        as_of_candidates.append(str(price_snap.get("ts")))
                    meta = snap if isinstance(snap, dict) else {}
                    if meta.get("score") is not None:
                        score = meta.get("score")
                    if meta.get("action_kind"):
                        action_kind = str(meta.get("action_kind"))
                    if meta.get("rebound"):
                        rebound = meta.get("rebound")
                    if meta.get("floor"):
                        floor = meta.get("floor")
                else:
                    field_price = h.get("current_price", h.get("eval_price"))
                    if field_price in (None, "") and h.get("price") not in (None, ""):
                        field_price = h.get("price")
                    if _num(field_price) > 0:
                        price = _num(field_price)
                        source = "holding_field"
                    else:
                        price = avg
                        source = "avg_price_fallback"
                cost = avg * qty
                eval_krw = price * qty
                pnl = eval_krw - cost
                ret = (pnl / cost * 100.0) if cost > 0 else 0.0
                sources.add(source)
                holdings.append(
                    {
                        "account": str(acct_name),
                        "code": code_key or code,
                        "name": str(h.get("name") or code),
                        "short_name": short_holding_name(str(h.get("name") or code)),
                        "qty": qty,
                        "avg_price": int(round(avg)),
                        "current_price": int(round(price)),
                        "cost_krw": int(round(cost)),
                        "eval_krw": int(round(eval_krw)),
                        "pnl_krw": int(round(pnl)),
                        "return_pct": round(ret, 2),
                        "breakeven_gain_needed_pct": breakeven_gain_needed_pct(ret),
                        "sector": _holding_sector(code_key or code, str(h.get("name") or ""), sector, sector_by_code),
                        "price_source": source,
                        "fee_tax_pct": fee,
                        "score": score,
                        "action_kind": action_kind,
                        "rebound_target_price": rebound,
                        "final_floor_price": floor,
                        "note": str(h.get("note") or ""),
                    }
                )
            except (TypeError, ValueError):
                continue

    total_eval = sum(int(h["eval_krw"]) for h in holdings)
    total_cost = sum(int(h["cost_krw"]) for h in holdings)
    for h in holdings:
        h["weight_pct"] = round((h["eval_krw"] / total_eval * 100.0) if total_eval else 0.0, 2)

    total_pnl = total_eval - total_cost
    total_ret = (total_pnl / total_cost * 100.0) if total_cost else 0.0
    sector_map: dict[str, int] = {}
    sector_holdings: dict[str, list[dict]] = {}
    for h in holdings:
        sector_map[h["sector"]] = sector_map.get(h["sector"], 0) + int(h["eval_krw"])
        sector_holdings.setdefault(h["sector"], []).append(
            {
                "account": h["account"],
                "code": h["code"],
                "name": h["name"],
                "short_name": h.get("short_name") or short_holding_name(h["name"]),
                "qty": h["qty"],
                "eval_krw": h["eval_krw"],
                "pnl_krw": h["pnl_krw"],
                "return_pct": h["return_pct"],
                "weight_pct": h["weight_pct"],
                "price_source": h.get("price_source") or "",
            }
        )
    sector_breakdown = [
        {
            "sector": name,
            "eval_krw": val,
            "weight_pct": round((val / total_eval * 100.0) if total_eval else 0.0, 2),
            "holdings": sorted(sector_holdings.get(name) or [], key=lambda row: -int(row["eval_krw"])),
        }
        for name, val in sorted(sector_map.items(), key=lambda kv: -kv[1])
    ]

    all_lots: dict[str, list[dict]] = {}
    for acct_name, acct in analysis_accounts.items():
        if not isinstance(acct, dict):
            continue
        for h in acct.get("holdings") or []:
            if not isinstance(h, dict) or not h.get("code"):
                continue
            code = str(h.get("code"))
            code = code.zfill(6) if code.isdigit() else code
            all_lots.setdefault(code, []).append({"account": str(acct_name), "name": str(h.get("name") or code)})
    cross_duplicates = []
    for code, lots in all_lots.items():
        accts = sorted({x["account"] for x in lots})
        if len(accts) >= 2:
            cross_duplicates.append({"code": code, "name": lots[0]["name"], "accounts": accts})

    bundle: dict = {}
    labels: dict = {}
    try:
        from trading.loss_min_planner import PLAYBOOK_LABELS, build_loss_min_bundle

        labels = dict(PLAYBOOK_LABELS)
        rows = [
            {
                "code": h["code"],
                "name": h["name"],
                "qty": h["qty"],
                "price": h["current_price"],
                "avg_price": h["avg_price"],
                "return_pct": h["return_pct"],
                "pnl_krw": h["pnl_krw"],
                "weight_pct": h["weight_pct"],
                "total_score": h.get("score"),
                "action_kind": h.get("action_kind") or "",
                "rebound_target_price": h.get("rebound_target_price"),
                "final_floor_price": h.get("final_floor_price"),
            }
            for h in holdings
        ]
        source = SimpleNamespace(rows=rows, account="" if selected == "all" else selected)
        cross = {
            "duplicates": cross_duplicates,
            "sector_weights": {s["sector"]: s["weight_pct"] for s in sector_breakdown if s["sector"] != "미분류"},
            "thresholds": {"sector_pct": 50},
        }
        bundle = build_loss_min_bundle(source, cross_account_risk=cross)
    except Exception as exc:
        warnings.append(f"loss_min:{type(exc).__name__}")
        bundle = {"enabled": False, "available_playbooks": [], "offset_unavailable_reason": "계산 실패"}

    advice: dict[str, list] = {}
    for acct_name in names if selected == "all" else [selected]:
        advice[acct_name] = _advice_rows(acct_name, warnings)
    # missing history warning is the same file; keep one copy
    warnings = list(dict.fromkeys(warnings))

    if not holdings:
        price_source = ""
    elif not sources:
        price_source = "avg_price_fallback"
    elif len(sources) == 1:
        price_source = next(iter(sources))
    elif "avg_price_fallback" in sources:
        price_source = "mixed_fallback"
    elif sources == {"snapshot", "holding_field"}:
        price_source = "mixed_snapshot_holding"
    else:
        price_source = "mixed"

    rebound_cut = 0
    for ladder in bundle.get("rebound_ladders") or []:
        if not isinstance(ladder, dict):
            continue
        target = _num(ladder.get("target_pnl_krw"))
        floor_pnl = _num(ladder.get("floor_loss_krw"))
        rebound_cut += int(round(max(0.0, target - floor_pnl)))

    summary = {
        "total_cost_krw": int(total_cost),
        "total_eval_krw": int(total_eval),
        "total_pnl_krw": int(total_pnl),
        "total_return_pct": round(total_ret, 2),
        "portfolio_breakeven_gain_pct": breakeven_gain_needed_pct(total_ret) if total_ret < 0 else 0.0,
        "gain_count": sum(1 for h in holdings if h["return_pct"] > 0),
        "loss_count": sum(1 for h in holdings if h["return_pct"] < 0),
        "flat_count": sum(1 for h in holdings if h["return_pct"] == 0),
        "severe_loss_count": sum(1 for h in holdings if h["return_pct"] <= -20),
        "offset_freed_cash_krw": int(
            sum(_num(p.get("freed_cash_krw")) for p in (bundle.get("offset_plans") or []) if isinstance(p, dict))
        ),
        "small_trim_freed_cash_krw": int(
            sum(_num(p.get("freed_cash_krw")) for p in (bundle.get("small_trims") or []) if isinstance(p, dict))
        ),
        "step_trim_defense_krw": int(
            sum(_num(p.get("extra_drop_defense_krw")) for p in (bundle.get("step_trims") or []) if isinstance(p, dict))
        ),
        "rebound_loss_reduction_krw": rebound_cut,
    }
    payload = scrub_secrets(
        {
            "as_of": max(as_of_candidates) if as_of_candidates else datetime.now(_KST).isoformat(timespec="seconds"),
            "price_source": price_source,
            "price_source_label": "보유 없음" if not holdings else price_source_label(price_source),
            "selected_account": selected,
            "accounts": names,
            "fee_tax_pct": fee,
            "summary": summary,
            "holdings": holdings,
            "sector_breakdown": sector_breakdown,
            "cross_duplicates": cross_duplicates,
            "loss_min_bundle": bundle,
            "playbook_labels": labels,
            "advice_history": advice,
            "warnings": warnings,
            "warning_labels": warning_labels(warnings),
        }
    )
    _EXT_CACHE["key"] = cache_key
    _EXT_CACHE["at"] = now
    _EXT_CACHE["payload"] = payload
    return json.loads(json.dumps(payload))


def _notice_date(at: str) -> str:
    raw = str(at or "").strip()
    if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-":
        return raw[:10]
    return ""


def _iso_week_span(day: date) -> tuple[str, str, str]:
    monday = day - timedelta(days=day.weekday())
    sunday = monday + timedelta(days=6)
    key = f"{monday.isocalendar().year}-W{monday.isocalendar().week:02d}"
    label = f"{monday.month}/{monday.day}–{sunday.month}/{sunday.day}"
    return key, label, monday.isoformat()


def _history_item_from_notice(raw: dict) -> dict | None:
    title = str(raw.get("title") or "").strip()
    if not title and not raw.get("id"):
        return None
    at = str(raw.get("at") or "")
    files = []
    for path in raw.get("files") or []:
        rel = str(path or "").replace("\\", "/").strip()
        if not rel or rel.endswith("config/config.py") or "config/config.py" in rel:
            continue
        files.append(rel)
    pr = raw.get("pr")
    try:
        pr_n = int(pr) if pr not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        pr_n = None
    details = [str(x).strip() for x in (raw.get("details") or []) if str(x).strip()]
    return {
        "id": str(raw.get("id") or ""),
        "at": at,
        "date": _notice_date(at),
        "title": title or "제목 없음",
        "summary": str(raw.get("summary") or "").strip(),
        "details": details,
        "files": files,
        "pr": pr_n,
    }


def load_enhancement_history() -> dict:
    """고도화 이력 — git 동기 change_notices 우선, 없으면 로컬 changelog."""
    items: list[dict] = []
    warning = ""
    try:
        from utils.changelog import load_change_notices, load_entries

        for raw in load_change_notices(_ROOT):
            item = _history_item_from_notice(raw if isinstance(raw, dict) else {})
            if item:
                items.append(item)
        if not items:
            for entry in load_entries():
                item = _history_item_from_notice(
                    {
                        "id": f"local-{entry.id}",
                        "at": entry.at,
                        "title": entry.title,
                        "summary": entry.summary,
                        "details": list(entry.details or []),
                        "files": [f.path for f in (entry.files or [])],
                        "pr": entry.pr,
                    }
                )
                if item:
                    items.append(item)
    except Exception:
        warning = "변경 이력을 읽지 못했습니다."
        items = []

    items.sort(key=lambda row: str(row.get("at") or ""), reverse=True)

    daily_map: dict[str, list[dict]] = {}
    weekly_map: dict[str, dict] = {}
    for item in items:
        day_key = item.get("date") or "날짜 없음"
        daily_map.setdefault(day_key, []).append(item)
        try:
            day = date.fromisoformat(day_key) if day_key != "날짜 없음" else None
        except ValueError:
            day = None
        if day is None:
            week_key, week_label, week_start = "unknown", "날짜 없음", ""
        else:
            week_key, week_label, week_start = _iso_week_span(day)
        bucket = weekly_map.setdefault(
            week_key,
            {"week": week_key, "label": week_label, "start": week_start, "count": 0, "highlights": []},
        )
        bucket["count"] += 1
        if len(bucket["highlights"]) < 8:
            bucket["highlights"].append(
                {
                    "title": item["title"],
                    "summary": item["summary"],
                    "pr": item["pr"],
                    "at": item["at"],
                }
            )

    daily = [
        {"date": key, "count": len(rows), "items": rows}
        for key, rows in sorted(daily_map.items(), key=lambda kv: kv[0], reverse=True)
    ]
    weekly = sorted(weekly_map.values(), key=lambda row: str(row.get("start") or ""), reverse=True)
    if not items and not warning:
        warning = "기록된 고도화 이력이 없습니다."

    return scrub_secrets(
        {
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
            "count": len(items),
            "weekly": weekly,
            "daily": daily,
            "source": items[:300],
            "data_warning": warning,
        }
    )


_SCHED_CACHE: dict[str, Any] = {"at": 0.0, "payload": None}

_HEALTH_LABELS = {
    "off": "꺼짐",
    "weekend_wait": "휴장 대기",
    "error": "오류",
    "stale": "감시 중단",
    "missed": "지연·미실행",
    "running": "실행 중",
    "ok": "정상",
    "unknown": "상태 미기록",
}
_STATUS_LABELS = {
    "ok": "성공",
    "error": "실패",
    "skipped": "건너뜀",
    "running": "실행 중",
}
_SCHEDULER_LABELS = {
    "exit": "통합 스케줄러",
    "nextday": "추천 스케줄러",
    "renewal": "토큰 갱신",
    "reservation": "예약 실행",
    "elevate": "고도화 제안",
}


def _dashboard_schedule_cfg() -> dict[str, Any]:
    defaults = {
        "missed_grace_min": 10,
        "heartbeat_stale_sec": 180,
        "heartbeat_write_interval_sec": 30,
        "run_history_max_lines": 200,
    }
    try:
        from utils.file_io import load_json
        from utils.settings import DEFAULT_FILE, load_settings

        file_defaults = load_json(DEFAULT_FILE).get("dashboard_schedule") or {}
        current = (load_settings() or {}).get("dashboard_schedule") or {}
        merged = {**defaults, **file_defaults, **current}
    except Exception:
        merged = dict(defaults)
    return {
        "missed_grace_min": max(1, int(merged.get("missed_grace_min", 10) or 10)),
        "heartbeat_stale_sec": max(30, int(merged.get("heartbeat_stale_sec", 180) or 180)),
        "heartbeat_write_interval_sec": max(5, int(merged.get("heartbeat_write_interval_sec", 30) or 30)),
        "run_history_max_lines": max(20, int(merged.get("run_history_max_lines", 200) or 200)),
    }


def _parse_iso(value: str) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_KST)
    return dt.astimezone(_KST)


def _slot_dt(day: date, hhmm: str) -> datetime | None:
    try:
        hour_s, minute_s = str(hhmm).split(":", 1)
        return datetime(day.year, day.month, day.day, int(hour_s), int(minute_s), tzinfo=_KST)
    except (TypeError, ValueError):
        return None


def _schedule_row_is_issue(row: dict[str, Any]) -> bool:
    """휴장 대기여도 마지막 실행 실패는 지연·오류로 본다."""
    if str(row.get("health") or "") in ("error", "missed", "stale"):
        return True
    return str(row.get("last_status") or "") == "error"


def evaluate_schedule_health(
    *,
    enabled: bool,
    weekday_only: bool,
    now: datetime,
    slots: list[str],
    job: dict[str, Any] | None,
    heartbeat_at: str | None,
    grace_min: int = 10,
    heartbeat_stale_sec: int = 180,
    trading_day_only: bool = False,
) -> dict[str, str]:
    """스케줄 한 건의 현재 건강 상태를 판정한다."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=_KST)
    else:
        now = now.astimezone(_KST)
    job = job or {}
    last_status = str(job.get("last_status") or "")
    if not enabled:
        return {"health": "off", "health_label": _HEALTH_LABELS["off"], "health_reason": "설정에서 꺼져 있습니다."}
    if weekday_only and now.weekday() >= 5:
        reason = "평일 전용 스케줄이라 주말에는 실행하지 않습니다."
        if last_status == "error":
            reason += " 마지막 실행은 실패했습니다."
        return {
            "health": "weekend_wait",
            "health_label": _HEALTH_LABELS["weekend_wait"],
            "health_reason": reason,
        }
    if trading_day_only:
        from utils.krx_calendar import krx_holiday_name

        holiday = krx_holiday_name(now)
        if holiday:
            reason = f"휴장일({holiday})이라 자동 매매를 실행하지 않습니다."
            if last_status == "error":
                reason += " 마지막 실행은 실패했습니다."
            return {
                "health": "weekend_wait",
                "health_label": _HEALTH_LABELS["weekend_wait"],
                "health_reason": reason,
            }
    today = now.strftime("%Y-%m-%d")
    today_errors = int(job.get("today_error_count") or 0) if job.get("today") == today else 0
    if last_status == "error" or today_errors > 0:
        return {"health": "error", "health_label": _HEALTH_LABELS["error"], "health_reason": "최근 실행이 실패했습니다."}
    hb = _parse_iso(str(heartbeat_at or ""))
    has_record = bool(job.get("last_run_at") or job.get("last_start_at") or heartbeat_at)
    if hb is not None and (now - hb).total_seconds() >= heartbeat_stale_sec:
        return {
            "health": "stale",
            "health_label": _HEALTH_LABELS["stale"],
            "health_reason": "담당 스케줄러 하트비트가 끊겼습니다.",
        }
    slot_map = job.get("slots") if job.get("today") == today and isinstance(job.get("slots"), dict) else {}
    missed_slots: list[str] = []
    for slot in slots:
        due = _slot_dt(now.date(), slot)
        if due is None:
            continue
        if now >= due + timedelta(minutes=grace_min) and slot not in slot_map:
            missed_slots.append(slot)
    if missed_slots:
        return {
            "health": "missed",
            "health_label": _HEALTH_LABELS["missed"],
            "health_reason": f"{missed_slots[0]} 예정 작업이 아직 기록되지 않았습니다.",
        }
    if last_status == "running":
        return {"health": "running", "health_label": _HEALTH_LABELS["running"], "health_reason": "작업이 실행 중입니다."}
    if hb is not None:
        return {"health": "ok", "health_label": _HEALTH_LABELS["ok"], "health_reason": "하트비트가 정상이고 도래한 작업이 기록되어 있습니다."}
    if not has_record:
        return {
            "health": "unknown",
            "health_label": _HEALTH_LABELS["unknown"],
            "health_reason": "재시작 이후 하트비트·실행 기록이 아직 없습니다.",
        }
    return {"health": "ok", "health_label": _HEALTH_LABELS["ok"], "health_reason": "오늘 실행 기록이 있습니다."}


def _next_run_at(
    now: datetime,
    slots: list[str],
    *,
    enabled: bool,
    weekday_only: bool,
    trading_day_only: bool = False,
) -> str:
    if not enabled or not slots:
        return ""
    ordered = sorted(set(slots))
    for offset in range(0, 16):
        day = now.date() + timedelta(days=offset)
        if weekday_only and day.weekday() >= 5:
            continue
        if trading_day_only:
            from utils.krx_calendar import is_krx_trading_day

            if not is_krx_trading_day(day):
                continue
        for slot in ordered:
            due = _slot_dt(day, slot)
            if due is not None and due > now:
                return due.isoformat(timespec="seconds")
    return ""


def _elevate_slots(interval_min: int) -> list[str]:
    interval = max(5, min(60, int(interval_min or 10)))
    return [f"{hour:02d}:{minute:02d}" for hour in range(24) for minute in range(0, 60, interval)]


def _auto_buy_schedule_readonly() -> dict[str, Any]:
    """정기 매수 설정을 읽기만 한다. 레거시 승격 저장은 하지 않는다."""
    try:
        from utils.file_io import load_json
        from utils.settings import DEFAULT_FILE, load_settings

        defaults = load_json(DEFAULT_FILE).get("auto_buy_schedule") or {}
        current = (load_settings() or {}).get("auto_buy_schedule") or {}
        merged = {**defaults, **current}
        schedule = merged.get("schedule") or []
        slots = sorted({str(t).strip() for t in schedule if str(t).strip()}) if isinstance(schedule, list) else []
        return {"enabled": bool(merged.get("enabled", True)), "schedule": slots}
    except Exception:
        return {"enabled": True, "schedule": []}


def _schedule_catalog(now: datetime) -> list[dict[str, Any]]:
    from utils.reservations import list_reservations
    from utils.settings import (
        get_auto_sell_settings,
        get_daily_briefing,
        get_elevate_cycle,
        get_git_sync_time,
        get_login_renewal,
        get_market_hours,
        get_nextday_pick,
        get_recm_perf_time,
        get_watch_real_jobs,
        get_watch_real_log,
    )

    items: list[dict[str, Any]] = []

    def add(**kwargs: Any) -> None:
        items.append(kwargs)

    renewal = get_login_renewal()
    add(
        key="renewal",
        name_ko="토큰 갱신",
        category_ko="로그인",
        scheduler="renewal",
        enabled=bool(renewal.get("enabled", True)),
        weekday_only=True,
        trading_day_only=True,
        slots=[str(renewal.get("time") or "08:55")],
        schedule_text=f"거래일 {renewal.get('time') or '08:55'}",
    )
    pick = get_nextday_pick()
    add(
        key="morning",
        name_ko="오전 매수 후보",
        category_ko="추천",
        scheduler="nextday",
        enabled=bool(pick.get("morning_enabled", True)),
        weekday_only=True,
        slots=[str(pick.get("morning_time") or "09:30")],
        schedule_text=f"평일 {pick.get('morning_time') or '09:30'}",
    )
    add(
        key="pick",
        name_ko="내일의 매수 후보",
        category_ko="추천",
        scheduler="nextday",
        enabled=bool(pick.get("enabled", True)),
        weekday_only=True,
        slots=[str(pick.get("time") or "21:00")],
        schedule_text=f"평일 {pick.get('time') or '21:00'}",
    )
    sell = get_auto_sell_settings()
    sell_slots = [str(t) for t in (sell.get("schedule") or [])]
    add(
        key="sell",
        name_ko="정기 매도 진단",
        category_ko="매매",
        scheduler="exit",
        enabled=bool(sell.get("enabled", True)),
        weekday_only=True,
        trading_day_only=True,
        slots=sell_slots,
        schedule_text=("거래일 " + " · ".join(sell_slots)) if sell_slots else "거래일 시각 없음",
    )
    buy = _auto_buy_schedule_readonly()
    buy_slots = [str(t) for t in (buy.get("schedule") or [])]
    add(
        key="buy",
        name_ko="정기 자동매수",
        category_ko="매매",
        scheduler="exit",
        enabled=bool(buy.get("enabled", True)),
        weekday_only=True,
        trading_day_only=True,
        slots=buy_slots,
        schedule_text=("거래일 " + " · ".join(buy_slots)) if buy_slots else "거래일 시각 없음",
    )
    real_jobs = get_watch_real_jobs()
    real_slots = sorted({str(t) for _a, t, _m in real_jobs})
    real_detail = " · ".join(f"{account} {hhmm}" for account, hhmm, _mode in real_jobs) or "시각 없음"
    add(
        key="real",
        name_ko="타사 계좌 점검",
        category_ko="외부계좌",
        scheduler="exit",
        enabled=bool(real_jobs),
        weekday_only=True,
        slots=real_slots,
        schedule_text=f"평일 {real_detail}",
    )
    perf_time = get_recm_perf_time()
    add(
        key="perf",
        name_ko="추천·복기 성과 갱신",
        category_ko="복기",
        scheduler="exit",
        enabled=bool(perf_time),
        weekday_only=True,
        slots=[perf_time] if perf_time else [],
        schedule_text=f"평일 {perf_time}" if perf_time else "꺼짐",
    )
    briefing = get_daily_briefing()
    add(
        key="briefing",
        name_ko="AI 시스템 브리핑",
        category_ko="점검",
        scheduler="exit",
        enabled=bool(briefing.get("enabled", True)),
        weekday_only=not bool(briefing.get("weekends", True)),
        slots=[str(briefing.get("time") or "10:45")],
        schedule_text=("매일 " if briefing.get("weekends", True) else "평일 ") + str(briefing.get("time") or "10:45"),
    )
    git_time = get_git_sync_time()
    add(
        key="gitsync",
        name_ko="GitHub 자동 업로드",
        category_ko="배포",
        scheduler="exit",
        enabled=bool(git_time),
        weekday_only=False,
        slots=[git_time] if git_time else [],
        schedule_text=f"매일 {git_time}" if git_time else "꺼짐",
    )
    elevate = get_elevate_cycle()
    elevate_on = bool(elevate.get("enabled", False))
    elevate_slots = _elevate_slots(int(elevate.get("interval_min", 10))) if elevate_on else []
    add(
        key="elevate",
        name_ko="AI 고도화 제안",
        category_ko="고도화",
        scheduler="elevate",
        enabled=elevate_on,
        weekday_only=not bool(elevate.get("weekends", True)),
        slots=elevate_slots,
        schedule_text=(
            f"{'매일' if elevate.get('weekends', True) else '평일'} {int(elevate.get('interval_min', 10))}분 간격"
            if elevate_on
            else "꺼짐"
        ),
    )
    reservations = []
    try:
        reservations = list_reservations()
    except Exception:
        reservations = []
    rsv_slots = sorted({str(item.get("time") or "") for item in reservations if item.get("time")})
    add(
        key="rsv",
        name_ko="사용자 예약 명령",
        category_ko="예약",
        scheduler="reservation",
        enabled=bool(reservations),
        weekday_only=not any(item.get("once") for item in reservations),
        slots=rsv_slots,
        schedule_text=f"등록 {len(reservations)}건" + (f" · 다음 후보 {rsv_slots[0]}" if rsv_slots else ""),
    )
    wr_log = get_watch_real_log()
    eod_time = str(wr_log.get("eod_digest_time") or "15:40")
    add(
        key="eod_digest",
        name_ko="장후 외부계좌 로그 요약",
        category_ko="외부계좌",
        scheduler="exit",
        enabled=bool(wr_log.get("eod_digest", True) and eod_time),
        weekday_only=True,
        slots=[eod_time] if eod_time else [],
        schedule_text=f"평일 {eod_time}",
    )
    market_start, _market_end = get_market_hours()
    add(
        key="deferred_sells",
        name_ko="장 개시 유예매도 재개",
        category_ko="매매",
        scheduler="exit",
        enabled=True,
        weekday_only=True,
        trading_day_only=True,
        slots=[market_start],
        schedule_text=f"거래일 장 개시 {market_start}",
    )
    add(
        key="resume_monitors",
        name_ko="장 개시 모니터 재개",
        category_ko="매매",
        scheduler="exit",
        enabled=True,
        weekday_only=True,
        trading_day_only=True,
        slots=[market_start],
        schedule_text=f"거래일 장 개시 {market_start}",
    )
    add(
        key="hold_close",
        name_ko="보유기간 검증",
        category_ko="매매",
        scheduler="exit",
        enabled=True,
        weekday_only=True,
        trading_day_only=True,
        slots=["15:15"],
        schedule_text="거래일 15:15 · 단타·역매공파·스윙 기한 점검 후 매도",
    )
    add(
        key="hold_catchup",
        name_ko="보유기간 미매도 청산",
        category_ko="매매",
        scheduler="exit",
        enabled=True,
        weekday_only=True,
        trading_day_only=True,
        slots=["10:00"],
        schedule_text="거래일 10:00 · 전일 미매도 사유 알림 후 매도",
    )
    return items


def _hold_schedule_error(job_key: str, at: str, error: str) -> str:
    """보유기간 스케줄 오류에 종목별 실패 사유를 붙인다. 기록이 없으면 원래 문구를 유지한다."""
    from utils.schedule_status import sanitize_error

    base = sanitize_error(error)
    phase = {"hold_close": "close", "hold_catchup": "catchup"}.get(job_key, "")
    if not phase or "보유기간 매도 실패" not in base:
        return base
    try:
        from trading.hold_expiry_log import failure_summary, failures_near, load_hold_sells

        rows = failures_near(load_hold_sells(), phase=phase, at=at)
    except Exception:
        rows = []
    if not rows:
        if "상세" not in base:
            return base + " · 상세 사유는 매매복기 보유기간 점검에서 확인"
        return base
    detail = failure_summary(rows)
    text = f"{base.split(' · ')[0]} · {detail}" if detail else base
    return text[:500]


def load_schedules_status(*, now: datetime | None = None, use_cache: bool = True) -> dict[str, Any]:
    """읽기 전용 스케줄 현황. 파일 누락·손상 시에도 빈 구조로 응답한다."""
    try:
        return _load_schedules_status(now=now, use_cache=use_cache)
    except Exception:
        stamp = datetime.now(_KST).isoformat(timespec="seconds")
        return {
            "as_of": stamp,
            "bot_active": False,
            "bot_label": "중단",
            "overall_health": "unknown",
            "overall_health_label": "상태 미기록",
            "summary": {
                "total": 0,
                "on_count": 0,
                "off_count": 0,
                "ok_count": 0,
                "issue_count": 0,
                "running_count": 0,
                "next_job_name": "",
                "next_run_at": "",
            },
            "schedulers": [],
            "items": [],
            "today_timeline": [],
            "recent_runs": [],
            "warnings": ["스케줄 현황을 읽지 못했습니다."],
            "now_hhmm": datetime.now(_KST).strftime("%H:%M"),
        }


def _load_schedules_status(*, now: datetime | None = None, use_cache: bool = True) -> dict[str, Any]:
    now = now or datetime.now(_KST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_KST)
    else:
        now = now.astimezone(_KST)
    if use_cache and _SCHED_CACHE.get("payload") and (time.time() - float(_SCHED_CACHE.get("at") or 0)) < 10:
        cached = _SCHED_CACHE["payload"]
        if isinstance(cached, dict):
            return json.loads(json.dumps(cached))

    from utils.schedule_status import load_recent_schedule_runs, load_schedule_status, sanitize_error

    cfg = _dashboard_schedule_cfg()
    status = load_schedule_status()
    runs = load_recent_schedule_runs(limit=40)
    bot = _systemctl_status("ai-stock")
    bot_active = str(bot.get("active") or "") == "active"
    warnings: list[str] = []
    if not bot_active:
        warnings.append("봇 프로세스가 가동 중이 아닙니다.")

    schedulers = []
    hb_map = status.get("schedulers") or {}
    stale_count = 0
    for key, label in _SCHEDULER_LABELS.items():
        hb = ""
        if isinstance(hb_map.get(key), dict):
            hb = str(hb_map[key].get("heartbeat_at") or "")
        parsed = _parse_iso(hb)
        fresh = bool(parsed and (now - parsed).total_seconds() < cfg["heartbeat_stale_sec"])
        if hb and not fresh:
            stale_count += 1
        schedulers.append(
            {
                "key": key,
                "name_ko": label,
                "heartbeat_at": hb,
                "alive": fresh,
                "status_label": "생존" if fresh else ("기록 없음" if not hb else "하트비트 끊김"),
            }
        )
    if bot_active and stale_count:
        warnings.append("봇은 가동 중이지만 일부 스케줄러 하트비트가 끊겼습니다.")
    if bot_active and not any(row["heartbeat_at"] for row in schedulers):
        warnings.append("봇은 가동 중이나 스케줄 하트비트가 아직 기록되지 않았습니다.")

    items_out: list[dict[str, Any]] = []
    timeline: list[dict[str, Any]] = []
    jobs = status.get("jobs") or {}
    today = now.strftime("%Y-%m-%d")
    weekend = now.weekday() >= 5

    for spec in _schedule_catalog(now):
        job = jobs.get(spec["key"]) if isinstance(jobs.get(spec["key"]), dict) else {}
        hb = ""
        sched_row = hb_map.get(spec["scheduler"])
        if isinstance(sched_row, dict):
            hb = str(sched_row.get("heartbeat_at") or "")
        trading_day_only = bool(spec.get("trading_day_only"))
        health = evaluate_schedule_health(
            enabled=bool(spec["enabled"]),
            weekday_only=bool(spec["weekday_only"]),
            now=now,
            slots=list(spec["slots"]),
            job=job,
            heartbeat_at=hb,
            grace_min=cfg["missed_grace_min"],
            heartbeat_stale_sec=cfg["heartbeat_stale_sec"],
            trading_day_only=trading_day_only,
        )
        next_at = _next_run_at(
            now,
            list(spec["slots"]),
            enabled=bool(spec["enabled"]),
            weekday_only=bool(spec["weekday_only"]),
            trading_day_only=trading_day_only,
        )
        last_status = str(job.get("last_status") or "")
        items_out.append(
            {
                "key": spec["key"],
                "name_ko": spec["name_ko"],
                "category_ko": spec["category_ko"],
                "enabled": bool(spec["enabled"]),
                "schedule_text": spec["schedule_text"],
                "health": health["health"],
                "health_label": health["health_label"],
                "health_reason": health["health_reason"],
                "last_run_at": str(job.get("last_run_at") or ""),
                "last_status": last_status,
                "last_status_label": _STATUS_LABELS.get(last_status, "기록 없음"),
                "last_duration_ms": int(job.get("last_duration_ms") or 0),
                "last_error": _hold_schedule_error(
                    spec["key"],
                    str(job.get("last_run_at") or ""),
                    str(job.get("last_error") or ""),
                ),
                "next_run_at": next_at,
                "today_done_count": int(job.get("today_done_count") or 0) if job.get("today") == today else 0,
                "today_error_count": int(job.get("today_error_count") or 0) if job.get("today") == today else 0,
            }
        )
        slot_map = job.get("slots") if job.get("today") == today and isinstance(job.get("slots"), dict) else {}
        holiday_skip = False
        if spec.get("trading_day_only"):
            from utils.krx_calendar import is_krx_trading_day

            holiday_skip = not weekend and not is_krx_trading_day(now.date())
        show_today = bool(spec["enabled"]) and not (spec["weekday_only"] and weekend) and not holiday_skip
        for slot in spec["slots"]:
            due = _slot_dt(now.date(), slot)
            if due is None:
                continue
            recorded = slot_map.get(slot) if isinstance(slot_map.get(slot), dict) else None
            if not spec["enabled"]:
                state = "off"
            elif spec["weekday_only"] and weekend:
                state = "weekend_wait"
            elif holiday_skip:
                state = "weekend_wait"
            elif recorded and recorded.get("status") == "error":
                state = "error"
            elif recorded:
                state = "done"
            elif show_today and now >= due + timedelta(minutes=cfg["missed_grace_min"]):
                state = "missed"
            else:
                state = "upcoming"
            timeline.append(
                {
                    "time": slot,
                    "job_key": spec["key"],
                    "name_ko": spec["name_ko"],
                    "state": state,
                }
            )

    timeline.sort(key=lambda row: (row["time"], row["job_key"]))
    on_items = [row for row in items_out if row["enabled"]]
    issue_items = [row for row in items_out if _schedule_row_is_issue(row)]
    upcoming = [row for row in on_items if row["next_run_at"]]
    upcoming.sort(key=lambda row: row["next_run_at"])
    next_job = upcoming[0] if upcoming else None
    if any(row["health"] == "error" or row.get("last_status") == "error" for row in items_out):
        overall = "error"
    elif issue_items or (bot_active and stale_count):
        overall = "warn"
    elif not any(row["heartbeat_at"] for row in schedulers):
        overall = "unknown"
    else:
        overall = "ok"
    overall_labels = {"ok": "정상", "warn": "주의", "error": "오류", "unknown": "상태 미기록"}

    recent = []
    for row in runs[-40:]:
        recent.append(
            {
                "at": str(row.get("at") or ""),
                "job_key": str(row.get("job_key") or ""),
                "slot": str(row.get("slot") or ""),
                "status": str(row.get("status") or ""),
                "status_label": _STATUS_LABELS.get(str(row.get("status") or ""), str(row.get("status") or "")),
                "duration_ms": int(row.get("duration_ms") or 0),
                "error": _hold_schedule_error(
                    str(row.get("job_key") or ""),
                    str(row.get("at") or ""),
                    str(row.get("error") or ""),
                ),
            }
        )

    payload = scrub_secrets(
        {
            "as_of": now.isoformat(timespec="seconds"),
            "bot_active": bot_active,
            "bot_label": "가동 중" if bot_active else "중단",
            "overall_health": overall,
            "overall_health_label": overall_labels[overall],
            "summary": {
                "total": len(items_out),
                "on_count": len(on_items),
                "off_count": len(items_out) - len(on_items),
                "ok_count": sum(
                    1
                    for row in items_out
                    if row["health"] in ("ok", "weekend_wait") and not _schedule_row_is_issue(row)
                ),
                "issue_count": len(issue_items),
                "running_count": sum(1 for row in items_out if row["health"] == "running"),
                "next_job_name": next_job["name_ko"] if next_job else "",
                "next_run_at": next_job["next_run_at"] if next_job else "",
            },
            "schedulers": schedulers,
            "items": items_out,
            "today_timeline": timeline,
            "recent_runs": recent[-40:],
            "warnings": warnings,
            "now_hhmm": now.strftime("%H:%M"),
        }
    )
    if use_cache:
        _SCHED_CACHE["at"] = time.time()
        _SCHED_CACHE["payload"] = payload
    return json.loads(json.dumps(payload))


