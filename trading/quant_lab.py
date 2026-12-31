"""클로즈드루프 퀀트 랩 — 로그 기반 워크포워드 검증과 승인형 가중치 반영.

원본 로그는 로컬에만 읽고, 브로커 TR 은 호출하지 않는다.
운영 settings.json 은 승인(promote)과 롤백에서만 바꾼다.

CLI:
  python -m trading.quant_lab run
  python -m trading.quant_lab status
  python -m trading.quant_lab promote <candidate_id>
  python -m trading.quant_lab rollback
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

_KST = ZoneInfo("Asia/Seoul")
_ROOT = Path(__file__).resolve().parent.parent

_SIGNAL_TAGS = (
    "EVENT_TAILWIND_BUY",
    "US_LAG_CATCHUP",
    "KR_LEADER_DECOUPLING",
    "SUPER_RISK_ON",
    "US_GAP_OVEREXTENDED",
    "PRE_EVENT",
    "RISK_OFF",
    "NONE",
)
_SWEEP = {
    "us_sector_weight_morning": (0.50, 0.55, 0.60, 0.65),
    "us_sector_weight_pick": (0.50, 0.55, 0.60),
    "max_gap_excess_pct": (1.5, 2.0, 2.5, 3.0),
    "lag_bonus_pts": (6.0, 8.0, 10.0),
    "tailwind_bonus_high": (8.0, 10.0, 12.0, 14.0),
}
_KEY_BLOCK = {
    "us_sector_weight_morning": "nextday_pick",
    "us_sector_weight_pick": "nextday_pick",
    "lag_bonus_pts": "nextday_pick",
    "tailwind_bonus_high": "nextday_pick",
    "max_gap_excess_pct": "us_open_bias",
}
_DEFAULTS = {
    "enabled": True,
    "min_sample_size": 15,
    "train_ratio": 0.70,
    "max_oos_degradation_pct": 35.0,
    "max_mdd_ratio": 1.15,
    "drift_window_days": 14,
    "drift_warn_ev_pct": -0.5,
    "drift_warn_win_rate": 38.0,
    "auto_schedule_time": "16:30",
    "require_manual_approval": True,
    "lookback_days": 60,
}
_EMOJI_RANGES = ((0x1F300, 0x1FAFF), (0x2700, 0x27BF), (0x1F1E6, 0x1F1FF))


def lab_paths(root: Path | None = None) -> dict[str, Path]:
    base = root or _ROOT
    data = base / "config" / "data"
    return {
        "root": base,
        "settings": data / "settings.json",
        "settings_default": data / "settings-default.json",
        "candidates": data / "quant_lab_candidates.json",
        "report": data / "quant_lab_report.json",
        "audit": data / "quant_lab_audit.jsonl",
        "backups": data / "backups",
        "pick_history": base / "logs" / "nextday_pick" / "pick_history.jsonl",
        "morning_history": base / "logs" / "nextday_pick" / "morning_history.jsonl",
        "skip_audit": base / "logs" / "buy_skip_audit.jsonl",
    }


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return default


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def lab_settings(root: Path | None = None) -> dict[str, Any]:
    paths = lab_paths(root)
    merged = dict(_DEFAULTS)
    for path in (paths["settings_default"], paths["settings"]):
        raw = _read_json(path, {})
        block = raw.get("quant_lab") if isinstance(raw, dict) else None
        if isinstance(block, dict):
            merged.update(block)
    return merged


def live_params(root: Path | None = None) -> dict[str, float]:
    paths = lab_paths(root)
    defaults = _read_json(paths["settings_default"], {})
    current = _read_json(paths["settings"], {})
    if not isinstance(defaults, dict):
        defaults = {}
    if not isinstance(current, dict):
        current = {}
    out: dict[str, float] = {}
    fallback = {
        "us_sector_weight_morning": 0.55,
        "us_sector_weight_pick": 0.50,
        "max_gap_excess_pct": 3.0,
        "lag_bonus_pts": 0.0,
        "tailwind_bonus_high": 0.0,
    }
    for key, block in _KEY_BLOCK.items():
        value = fallback[key]
        for src in (defaults, current):
            section = src.get(block) if isinstance(src.get(block), dict) else {}
            if key in section:
                try:
                    value = float(section[key])
                except (TypeError, ValueError):
                    pass
        out[key] = value
    return out


def iter_jsonl(path: Path) -> Iterable[dict]:
    if not path.is_file():
        return
    try:
        handle = path.open(encoding="utf-8")
    except OSError:
        return
    with handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                yield row


def _parse_ts(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        stamp = None
    if stamp is not None:
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=_KST)
        return stamp
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y%m%d", "%Y-%m-%d"):
        try:
            stamp = datetime.strptime(text[:19] if fmt.startswith("%Y-%m-%d %H") else text[:10] if fmt == "%Y-%m-%d" else text[:8], fmt)
            return stamp.replace(tzinfo=_KST)
        except ValueError:
            continue
    return None


def _norm_code(raw: Any) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return digits.zfill(6) if digits else ""


def _tag_from_text(text: str) -> str:
    upper = str(text or "").upper()
    if "PRE_EVENT" in upper:
        return "PRE_EVENT"
    for tag in _SIGNAL_TAGS:
        if tag != "NONE" and tag != "PRE_EVENT" and tag in upper:
            return tag
    return "NONE"


def _regime_from_text(text: str) -> str:
    upper = str(text or "").upper()
    if "BEAR" in upper or "약세" in str(text or ""):
        return "BEAR"
    if "BULL" in upper or "강세" in str(text or ""):
        return "BULL"
    return "SIDEWAYS"


def _float(raw: Any) -> float | None:
    try:
        if raw is None or raw == "":
            return None
        return float(raw)
    except (TypeError, ValueError):
        return None


def compute_metrics(returns: list[float]) -> dict[str, Any]:
    n = len(returns)
    if n == 0:
        return {
            "sample_count": 0,
            "win_rate_pct": 0.0,
            "avg_win_pct": 0.0,
            "avg_loss_pct": 0.0,
            "profit_factor": 0.0,
            "avg_rr": 0.0,
            "ev_pct": 0.0,
            "mdd_contrib_pct": 0.0,
        }
    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r < 0]
    win_rate = len(wins) / n
    loss_rate = len(losses) / n
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_win / gross_loss) if gross_loss else (gross_win if gross_win else 0.0)
    avg_rr = (avg_win / abs(avg_loss)) if avg_loss else (avg_win if avg_win else 0.0)
    ev = win_rate * avg_win - loss_rate * abs(avg_loss)
    return {
        "sample_count": n,
        "win_rate_pct": round(win_rate * 100.0, 4),
        "avg_win_pct": round(avg_win, 4),
        "avg_loss_pct": round(avg_loss, 4),
        "profit_factor": round(profit_factor, 4),
        "avg_rr": round(avg_rr, 4),
        "ev_pct": round(ev, 4),
        "mdd_contrib_pct": round(max_drawdown(returns), 4),
    }


def max_drawdown(returns: list[float]) -> float:
    equity = 0.0
    peak = 0.0
    mdd = 0.0
    for ret in returns:
        equity += float(ret)
        peak = max(peak, equity)
        mdd = min(mdd, equity - peak)
    return abs(mdd)


def chronological_split(records: list[dict], train_ratio: float = 0.70) -> tuple[list[dict], list[dict]]:
    ordered = sorted(records, key=lambda row: (str(row.get("ts") or ""), str(row.get("code") or "")))
    if not ordered:
        return [], []
    ratio = min(0.95, max(0.05, float(train_ratio)))
    cut = int(len(ordered) * ratio)
    if cut <= 0:
        cut = 1 if len(ordered) > 1 else 0
    if cut >= len(ordered) and len(ordered) > 1:
        cut = len(ordered) - 1
    return ordered[:cut], ordered[cut:]


def next_session_day(day: str) -> str:
    """추천일 다음 거래일. 달력을 못 읽으면 주말만 건너뛴다."""
    try:
        cursor = datetime.strptime(day[:10], "%Y-%m-%d").date()
    except ValueError:
        return day
    cursor = cursor + timedelta(days=1)
    try:
        from utils.krx_calendar import is_krx_trading_day

        for _ in range(10):
            if is_krx_trading_day(cursor):
                return cursor.isoformat()
            cursor += timedelta(days=1)
    except Exception:
        while cursor.weekday() >= 5:
            cursor += timedelta(days=1)
    return cursor.isoformat()


def match_realized_return(
    realized: dict[tuple[str, str], float],
    code: str,
    day: str,
    *,
    pick_mode: str,
) -> float | None:
    """오전 추천은 당일 체결, 익일 추천은 다음 거래일 체결을 먼저 쓴다."""
    if pick_mode == "pick":
        nxt = realized.get((code, next_session_day(day)))
        if nxt is not None:
            return nxt
    return realized.get((code, day))


def _matched_fill_day(
    realized: dict[tuple[str, str], float],
    code: str,
    day: str,
    *,
    pick_mode: str,
) -> str | None:
    """match_realized_return 이 고른 체결일. 없으면 None."""
    if pick_mode == "pick":
        nxt = next_session_day(day)
        if (code, nxt) in realized:
            return nxt
    if (code, day) in realized:
        return day
    return None


def _combine_trip_returns(values: list[float]) -> float:
    """같은 날 같은 종목의 매매 수익률을 이어서 반영한다."""
    factor = 1.0
    for value in values:
        factor *= 1.0 + (float(value) / 100.0)
    return (factor - 1.0) * 100.0


def _trade_returns(root: Path) -> dict[tuple[str, str], float]:
    """체결 복기 수익률. 실패하면 빈 dict."""
    grouped: dict[tuple[str, str], list[float]] = {}
    try:
        from trading.trade_review import review_trades

        review = review_trades(90)
        trips = list(getattr(review, "trips", []) or [])
    except Exception:
        return {}
    for trip in trips:
        code = _norm_code(getattr(trip, "code", ""))
        entry = getattr(trip, "entry_time", None)
        if not code or entry is None:
            continue
        day = entry.strftime("%Y-%m-%d") if hasattr(entry, "strftime") else str(entry)[:10]
        try:
            grouped.setdefault((code, day), []).append(float(trip.pnl_pct))
        except Exception:
            continue
    return {key: _combine_trip_returns(values) for key, values in grouped.items() if values}


def _record(
    *,
    ts: datetime,
    code: str,
    return_pct: float | None,
    signal_tag: str,
    sector_code: str,
    market_regime: str,
    pick_mode: str,
    skipped: bool = False,
    gap_excess_pct: float | None = None,
    us_return_pct: float | None = None,
    kr_rank_score: float | None = None,
    us_score: float | None = None,
    lag: bool = False,
    tailwind: bool = False,
    skip_return_pct: float | None = None,
    group: str = "",
) -> dict[str, Any]:
    return {
        "ts": ts.isoformat(timespec="seconds"),
        "group": group or ts.strftime("%Y-%m-%d"),
        "code": code,
        "return_pct": return_pct,
        "signal_tag": signal_tag or "NONE",
        "sector_code": sector_code or "",
        "market_regime": market_regime or "SIDEWAYS",
        "pick_mode": pick_mode,
        "skipped": skipped,
        "gap_excess_pct": gap_excess_pct,
        "us_return_pct": us_return_pct,
        "kr_rank_score": kr_rank_score,
        "us_score": us_score,
        "lag": lag,
        "tailwind": tailwind,
        "skip_return_pct": skip_return_pct,
    }


def ingest_records(root: Path | None = None, *, lookback_days: int = 60) -> list[dict]:
    paths = lab_paths(root)
    cutoff = datetime.now(_KST) - timedelta(days=max(1, int(lookback_days)))
    realized = _trade_returns(paths["root"])
    rows: list[dict] = []

    def keep(ts: datetime | None) -> bool:
        return ts is not None and ts >= cutoff

    for raw in iter_jsonl(paths["pick_history"]):
        ts = _parse_ts(raw.get("run_at") or raw.get("ts"))
        if not keep(ts):
            continue
        regime = _regime_from_text(str(raw.get("regime_note") or ""))
        day = ts.strftime("%Y-%m-%d")
        for pick in raw.get("picks") or []:
            if not isinstance(pick, dict):
                continue
            code = _norm_code(pick.get("code"))
            meta = pick.get("us_sector") if isinstance(pick.get("us_sector"), dict) else {}
            tag = _tag_from_text(" ".join([
                str(pick.get("strategy_key") or ""),
                str(meta.get("signal_tag") or ""),
                str(pick.get("continuity_tag") or ""),
            ]))
            us_ret = _float(meta.get("us_return_pct"))
            lead = _float(meta.get("lead_return_pct"))
            rows.append(_record(
                ts=ts,
                code=code,
                return_pct=match_realized_return(realized, code, day, pick_mode="pick"),
                signal_tag=tag,
                sector_code=str(meta.get("sector_code") or ""),
                market_regime=regime,
                pick_mode="pick",
                group=str(raw.get("run_at") or day),
                us_return_pct=us_ret,
                kr_rank_score=_float(pick.get("rank_score") or pick.get("total")),
                us_score=_float(meta.get("effective_us_score")),
                lag=bool(us_ret is not None and lead is not None and us_ret > 0 and lead < us_ret),
                tailwind=bool(us_ret is not None and us_ret >= 0.8),
            ))

    for raw in iter_jsonl(paths["morning_history"]):
        ts = _parse_ts(raw.get("ts") or raw.get("run_at"))
        if not keep(ts):
            continue
        regime = _regime_from_text(str(raw.get("regime_note") or raw.get("us_regime") or ""))
        day = ts.strftime("%Y-%m-%d")
        for item in raw.get("items") or []:
            if not isinstance(item, dict):
                continue
            code = _norm_code(item.get("code"))
            meta = item.get("us_sector") if isinstance(item.get("us_sector"), dict) else {}
            tag = _tag_from_text(" ".join([
                str(item.get("continuity_tag") or ""),
                str(meta.get("signal_tag") or ""),
            ]))
            us_ret = _float(meta.get("us_return_pct"))
            lead = _float(meta.get("lead_return_pct"))
            rows.append(_record(
                ts=ts,
                code=code,
                return_pct=match_realized_return(realized, code, day, pick_mode="morning"),
                signal_tag=tag,
                sector_code=str(meta.get("sector_code") or ""),
                market_regime=regime,
                pick_mode="morning",
                group=str(raw.get("ts") or day),
                us_return_pct=us_ret,
                kr_rank_score=_float(item.get("total")),
                us_score=_float(meta.get("effective_us_score")),
                lag=bool(us_ret is not None and lead is not None and us_ret > 0 and lead < us_ret),
                tailwind=bool(us_ret is not None and us_ret >= 0.8),
            ))

    for raw in iter_jsonl(paths["skip_audit"]):
        ts = _parse_ts(raw.get("date") or raw.get("ts"))
        if not keep(ts):
            continue
        reason = str(raw.get("reason_code") or "")
        tag = _tag_from_text(reason)
        if "GAP" in reason.upper() and tag == "NONE":
            tag = "US_GAP_OVEREXTENDED"
        skip_ret = _float(raw.get("return_pct") or raw.get("fwd_return_pct") or raw.get("ret1"))
        rows.append(_record(
            ts=ts,
            code=_norm_code(raw.get("code")),
            return_pct=None,
            signal_tag=tag,
            sector_code=str(raw.get("sector_code") or ""),
            market_regime=_regime_from_text(str(raw.get("regime") or "")),
            pick_mode="pick",
            skipped=True,
            gap_excess_pct=_float(raw.get("gap_excess_pct") or raw.get("gap_pct")),
            skip_return_pct=skip_ret,
        ))

    # 같은 체결 수익률은 시간순으로 먼저 맞은 추천 표본에만 붙인다.
    consumed: set[tuple[str, str]] = set()
    for row in sorted(rows, key=lambda item: (str(item.get("ts") or ""), str(item.get("code") or ""))):
        if row.get("skipped") or row.get("return_pct") is None:
            continue
        code = str(row.get("code") or "")
        day = str(row.get("ts") or "")[:10]
        fill_day = _matched_fill_day(realized, code, day, pick_mode=str(row.get("pick_mode") or ""))
        if not fill_day:
            continue
        key = (code, fill_day)
        if key in consumed:
            row["return_pct"] = None
            continue
        consumed.add(key)

    # 추천 로그에 수익률이 없고 체결만 있는 경우를 보완한다.
    # 익일 추천은 다음 거래일 체결을 쓰므로, 그 체결일을 이미 쓴 것으로 본다.
    seen: set[tuple[str, str]] = set()
    for row in rows:
        if row.get("return_pct") is None:
            continue
        code = str(row.get("code") or "")
        day = str(row.get("ts") or "")[:10]
        seen.add((code, day))
        if str(row.get("pick_mode") or "") == "pick":
            seen.add((code, next_session_day(day)))
    for (code, day), ret in realized.items():
        if (code, day) in seen:
            continue
        ts = _parse_ts(day)
        if not keep(ts):
            continue
        rows.append(_record(
            ts=ts,
            code=code,
            return_pct=ret,
            signal_tag="NONE",
            sector_code="",
            market_regime="SIDEWAYS",
            pick_mode="pick",
        ))
    rows.sort(key=lambda row: (str(row.get("ts") or ""), str(row.get("code") or "")))
    return rows


def _closed(records: list[dict]) -> list[dict]:
    return [row for row in records if not row.get("skipped") and row.get("return_pct") is not None]


def segment_metrics(records: list[dict]) -> dict[str, list[dict]]:
    groups = {
        "signal_tag": {},
        "sector_code": {},
        "market_regime": {},
        "pick_mode": {},
    }
    for row in records:
        for key in groups:
            label = str(row.get(key) or ("NONE" if key == "signal_tag" else "UNKNOWN"))
            groups[key].setdefault(label, []).append(row)
    out: dict[str, list[dict]] = {}
    for key, bucket in groups.items():
        rows = []
        for label, items in sorted(bucket.items()):
            closed = _closed(items)
            metrics = compute_metrics([float(r["return_pct"]) for r in closed])
            skips = [float(r["skip_return_pct"]) for r in items if r.get("skipped") and r.get("skip_return_pct") is not None]
            metrics["skip_opportunity_cost_pct"] = round(sum(skips) / len(skips), 4) if skips else 0.0
            metrics["segment"] = label
            rows.append(metrics)
        out[key] = rows
    return out


def _score_record(row: dict, params: dict[str, float]) -> float | None:
    kr = _float(row.get("kr_rank_score"))
    us = _float(row.get("us_score"))
    if kr is None and us is None:
        return None
    mode = str(row.get("pick_mode") or "pick")
    weight = params["us_sector_weight_morning"] if mode == "morning" else params["us_sector_weight_pick"]
    base = float(kr or 0.0)
    if us is None:
        score = base
    else:
        score = float(us) * weight + base * (1.0 - weight)
    if row.get("lag"):
        score += float(params.get("lag_bonus_pts") or 0.0)
    if row.get("tailwind"):
        score += float(params.get("tailwind_bonus_high") or 0.0)
    return score


def apply_params(records: list[dict], params: dict[str, float], baseline: dict[str, float], *, top_n: int = 3) -> list[dict]:
    """후보 파라미터로 남길 표본만 고른다. 점수가 있으면 일자별로 다시 고른다."""
    gap_cut = float(params.get("max_gap_excess_pct") or baseline.get("max_gap_excess_pct") or 3.0)
    base_gap = float(baseline.get("max_gap_excess_pct") or 3.0)
    eligible: list[dict] = []
    unscored: list[dict] = []
    for row in records:
        gap = _float(row.get("gap_excess_pct"))
        if row.get("skipped"):
            if (
                gap is not None
                and row.get("skip_return_pct") is not None
                and gap_cut > base_gap
                and gap <= gap_cut
            ):
                virtual = dict(row)
                virtual["skipped"] = False
                virtual["return_pct"] = row.get("skip_return_pct")
                eligible.append(virtual)
            continue
        if gap is not None and gap > gap_cut:
            continue
        if _score_record(row, params) is None:
            unscored.append(row)
        else:
            eligible.append(row)
    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in eligible:
        key = (str(row.get("group") or row.get("ts") or "")[:19], str(row.get("pick_mode") or "pick"))
        grouped.setdefault(key, []).append(row)
    kept: list[dict] = list(unscored)
    limit = max(1, int(top_n))
    for items in grouped.values():
        ranked = sorted(items, key=lambda row: float(_score_record(row, params) or 0.0), reverse=True)
        kept.extend(ranked[:limit] if len(ranked) > limit else ranked)
    kept.sort(key=lambda row: (str(row.get("ts") or ""), str(row.get("code") or "")))
    return kept


def evaluate_candidate(
    records: list[dict],
    params: dict[str, float],
    baseline: dict[str, float],
    cfg: dict[str, Any],
) -> dict[str, Any]:
    filtered = apply_params(records, params, baseline)
    closed = _closed(filtered)
    train, oos = chronological_split(closed, float(cfg.get("train_ratio") or 0.70))
    base_closed = _closed(apply_params(records, baseline, baseline))
    _base_train, base_oos = chronological_split(base_closed, float(cfg.get("train_ratio") or 0.70))
    is_m = compute_metrics([float(r["return_pct"]) for r in train])
    oos_m = compute_metrics([float(r["return_pct"]) for r in oos])
    base_oos_m = compute_metrics([float(r["return_pct"]) for r in base_oos])
    reasons: list[str] = []
    min_n = int(cfg.get("min_sample_size") or 15)
    if len(closed) < min_n:
        reasons.append(f"sample_count {len(closed)} < {min_n}")
    is_ev = float(is_m["ev_pct"])
    oos_ev = float(oos_m["ev_pct"])
    base_ev = float(base_oos_m["ev_pct"])
    degrade_cap = float(cfg.get("max_oos_degradation_pct") or 35.0) / 100.0
    if is_ev > 0 and oos_ev < is_ev * (1.0 - degrade_cap):
        reasons.append("oos degradation exceeds cap")
    elif is_ev <= 0 and oos_ev < is_ev - abs(is_ev) * degrade_cap:
        reasons.append("oos degradation exceeds cap")
    if oos_ev <= base_ev:
        reasons.append("oos ev not above baseline")
    base_mdd = float(base_oos_m["mdd_contrib_pct"])
    cand_mdd = float(oos_m["mdd_contrib_pct"])
    if base_mdd <= 0:
        ratio = 1.0 if cand_mdd <= 0 else 99.0
    else:
        ratio = cand_mdd / base_mdd
    if ratio > float(cfg.get("max_mdd_ratio") or 1.15):
        reasons.append("mdd ratio exceeds cap")
    changed = {k: params[k] for k in params if abs(float(params[k]) - float(baseline.get(k, params[k]))) > 1e-9}
    return {
        "params": dict(params),
        "changed": changed,
        "sample_count": len(closed),
        "baseline_oos_ev": base_ev,
        "candidate_oos_ev": oos_ev,
        "candidate_is_ev": is_ev,
        "delta_ev": round(oos_ev - base_ev, 4),
        "mdd_ratio": round(ratio, 4),
        "candidate_oos_mdd_pct": oos_m["mdd_contrib_pct"],
        "oos_win_rate_pct": oos_m["win_rate_pct"],
        "oos_avg_rr": oos_m["avg_rr"],
        "reject_reasons": reasons,
        "passed": not reasons and bool(changed),
    }


def sweep_candidates(records: list[dict], baseline: dict[str, float], cfg: dict[str, Any]) -> list[dict]:
    found: list[dict] = []
    for key, values in _SWEEP.items():
        for value in values:
            if abs(float(value) - float(baseline.get(key, value))) < 1e-9:
                continue
            params = dict(baseline)
            params[key] = float(value)
            found.append(evaluate_candidate(records, params, baseline, cfg))
    found.sort(key=lambda row: (not row["passed"], -float(row["delta_ev"])))
    return found


def detect_drift(records: list[dict], cfg: dict[str, Any], *, now: datetime | None = None) -> list[dict]:
    stamp = now or datetime.now(_KST)
    window = int(cfg.get("drift_window_days") or 14)
    start = stamp - timedelta(days=window)
    warn_ev = float(cfg.get("drift_warn_ev_pct") or -0.5)
    warn_wr = float(cfg.get("drift_warn_win_rate") or 38.0)
    recent = []
    for row in _closed(records):
        ts = _parse_ts(row.get("ts"))
        if ts is not None and ts >= start:
            recent.append(row)
    warnings = []
    by_tag: dict[str, list[float]] = {}
    for row in recent:
        by_tag.setdefault(str(row.get("signal_tag") or "NONE"), []).append(float(row["return_pct"]))
    for tag, rets in sorted(by_tag.items()):
        metrics = compute_metrics(rets)
        if metrics["sample_count"] <= 0:
            continue
        if metrics["ev_pct"] < warn_ev or metrics["win_rate_pct"] < warn_wr:
            warnings.append({
                "tag": tag,
                "status": "DRIFT_WARN",
                "sample_count": metrics["sample_count"],
                "ev_pct": metrics["ev_pct"],
                "win_rate_pct": metrics["win_rate_pct"],
            })
    return warnings


def _has_emoji(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if any(lo <= code <= hi for lo, hi in _EMOJI_RANGES):
            return True
    return False


def format_report(report: dict[str, Any]) -> str:
    tags = list((report.get("segments") or {}).get("signal_tag") or [])
    ranked = sorted(tags, key=lambda row: float(row.get("ev_pct") or 0.0), reverse=True)
    top = ranked[0] if ranked else None
    bottom = ranked[-1] if ranked else None
    drift = report.get("drift") or []
    shadow = [c for c in (report.get("candidates") or []) if c.get("status") == "SHADOW"]
    lines = [
        "====================",
        "[1] 클로즈드루프 퀀트 랩 검증 요약",
        (
            f"* 분석 기간: 최근 {report.get('lookback_days', 60)}거래일 "
            f"(표본 {report.get('sample_count', 0)}건, IS {report.get('is_count', 0)} / OOS {report.get('oos_count', 0)})"
        ),
        f"* 드리프트 경고: {'없음' if not drift else ', '.join(str(d.get('tag')) for d in drift)}",
        "[2] 태그별 성과 상위 / 하위",
    ]
    if top:
        lines.append(
            f"* 상위: {top.get('segment')} (n={top.get('sample_count')}, 승률 {top.get('win_rate_pct')}%, "
            f"R:R {top.get('avg_rr')}, EV {top.get('ev_pct')}%)"
        )
    else:
        lines.append("* 상위: 표본 없음")
    if bottom:
        opp = bottom.get("skip_opportunity_cost_pct")
        lines.append(
            f"* 하위: {bottom.get('segment')} (n={bottom.get('sample_count')}, 승률 {bottom.get('win_rate_pct')}%, "
            f"R:R {bottom.get('avg_rr')}, EV {bottom.get('ev_pct')}%, 스킵 기회비용 {opp}%)"
        )
    else:
        lines.append("* 하위: 표본 없음")
    lines.append("[3] 워크포워드 승인 대기 후보 (SHADOW)")
    if not shadow:
        lines.append("* 승인 대기 후보 없음")
    for cand in shadow[:3]:
        changed = cand.get("params_changed") or cand.get("changed") or {}
        change_txt = ", ".join(f"{k} {v}" for k, v in changed.items()) or "변경 없음"
        lines.append(f"* 후보 ID: {cand.get('candidate_id')} | {change_txt}")
        lines.append(
            f"  - OOS EV: {cand.get('baseline_oos_ev')}% -> {cand.get('candidate_oos_ev')}% "
            f"({cand.get('delta_ev')}%p) | MDD 비율: {cand.get('mdd_ratio')}배"
        )
        lines.append("  - 상태: 승인 대기 (자동 반영 OFF)")
    lines.append("> 안내: 웹 대시보드 Quant Lab 탭 또는 quant_lab promote 명령으로 승인 반영 가능")
    lines.append("====================")
    text = "\n".join(lines)
    if _has_emoji(text):
        raise ValueError("퀀트 랩 알림에 이모지를 넣을 수 없습니다.")
    return text


def snapshot_payload(root: Path | None = None) -> dict[str, Any]:
    paths = lab_paths(root)
    report = _read_json(paths["report"], {})
    if not isinstance(report, dict) or not report:
        return {
            "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
            "sample_count": 0,
            "drift": [],
            "top_tags": [],
            "bottom_tags": [],
            "shadow": [],
            "baseline": {},
            "data_warning": "quant_lab 리포트 없음",
        }
    tags = list((report.get("segments") or {}).get("signal_tag") or [])
    ranked = sorted(tags, key=lambda row: float(row.get("ev_pct") or 0.0), reverse=True)
    live_status = {
        str(row.get("candidate_id") or ""): str(row.get("status") or "")
        for row in _load_candidates(paths["candidates"])
    }
    shadow = []
    for cand in report.get("candidates") or []:
        candidate_id = str(cand.get("candidate_id") or "")
        status = live_status.get(candidate_id) or str(cand.get("status") or "")
        if status != "SHADOW":
            continue
        shadow.append({
            "candidate_id": cand.get("candidate_id"),
            "status": "SHADOW",
            "params": cand.get("params_changed") or cand.get("changed") or {},
            "baseline_oos_ev": cand.get("baseline_oos_ev"),
            "candidate_oos_ev": cand.get("candidate_oos_ev"),
            "delta_ev": cand.get("delta_ev"),
            "sample_count": cand.get("sample_count"),
            "mdd_ratio": cand.get("mdd_ratio"),
            "candidate_oos_mdd_pct": cand.get("candidate_oos_mdd_pct"),
            "oos_win_rate_pct": cand.get("oos_win_rate_pct"),
            "oos_avg_rr": cand.get("oos_avg_rr"),
        })
    return {
        "as_of": report.get("as_of"),
        "sample_count": report.get("sample_count"),
        "is_count": report.get("is_count"),
        "oos_count": report.get("oos_count"),
        "lookback_days": report.get("lookback_days"),
        "baseline": report.get("baseline") or {},
        "baseline_metrics": report.get("baseline_oos") or {},
        "drift": report.get("drift") or [],
        "top_tags": ranked[:3],
        "bottom_tags": list(reversed(ranked[-3:])) if ranked else [],
        "shadow": shadow[:5],
        "data_warning": report.get("data_warning") or "",
    }


def run_lab(root: Path | None = None, *, records: list[dict] | None = None, notify: bool = False) -> dict[str, Any]:
    cfg = lab_settings(root)
    paths = lab_paths(root)
    if not bool(cfg.get("enabled", True)):
        return {"ok": False, "error": "quant_lab disabled"}
    lookback = int(cfg.get("lookback_days") or 60)
    rows = list(records) if records is not None else ingest_records(paths["root"], lookback_days=lookback)
    closed = _closed(rows)
    train, oos = chronological_split(closed, float(cfg.get("train_ratio") or 0.70))
    baseline = live_params(paths["root"])
    evaluated = sweep_candidates(rows, baseline, cfg)
    stamp = datetime.now(_KST)
    day = stamp.strftime("%Y%m%d")
    candidates = []
    seq = 1
    for item in evaluated:
        if not item.get("passed"):
            continue
        candidates.append({
            "candidate_id": f"ql_{day}_{seq:02d}",
            "created_at": stamp.isoformat(timespec="seconds"),
            "status": "SHADOW",
            "params": item["params"],
            "params_changed": item["changed"],
            "baseline_oos_ev": item["baseline_oos_ev"],
            "candidate_oos_ev": item["candidate_oos_ev"],
            "delta_ev": item["delta_ev"],
            "sample_count": item["sample_count"],
            "mdd_ratio": item["mdd_ratio"],
            "candidate_oos_mdd_pct": item["candidate_oos_mdd_pct"],
            "oos_win_rate_pct": item["oos_win_rate_pct"],
            "oos_avg_rr": item["oos_avg_rr"],
            "reject_reasons": [],
        })
        seq += 1
        if seq > 5:
            break
    base_oos = compute_metrics([float(r["return_pct"]) for r in oos])
    report = {
        "as_of": stamp.isoformat(timespec="seconds"),
        "lookback_days": lookback,
        "sample_count": len(closed),
        "is_count": len(train),
        "oos_count": len(oos),
        "baseline": baseline,
        "baseline_oos": base_oos,
        "segments": segment_metrics(rows),
        "drift": detect_drift(rows, cfg, now=stamp),
        "candidates": candidates,
        "rejected": [
            {"params": item["changed"], "reject_reasons": item["reject_reasons"]}
            for item in evaluated if not item.get("passed")
        ][:20],
        "data_warning": "" if closed else "청산·추천 수익률 표본 없음",
    }
    _write_json(paths["candidates"], {"updated_at": report["as_of"], "candidates": candidates})
    _write_json(paths["report"], report)
    text = format_report(report)
    if notify:
        try:
            from telegram.tel_send import send_message

            send_message(text)
        except Exception as exc:
            print(f"[quant_lab] 텔레그램 알림 실패: {type(exc).__name__}", flush=True)
    report["report_text"] = text
    report["ok"] = True
    return report


def _load_candidates(path: Path) -> list[dict]:
    raw = _read_json(path, {})
    if isinstance(raw, dict):
        rows = raw.get("candidates") or []
    elif isinstance(raw, list):
        rows = raw
    else:
        rows = []
    return [row for row in rows if isinstance(row, dict)]


def _append_audit(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _clear_open_context() -> None:
    try:
        from trading.us_open_bias import clear_context

        clear_context()
    except Exception:
        pass


def promote_candidate(candidate_id: str, root: Path | None = None) -> tuple[bool, str]:
    cfg = lab_settings(root)
    if not bool(cfg.get("require_manual_approval", True)):
        # 자동 반영은 허용하지 않는다. 승인 함수 호출 자체는 수동 경로다.
        pass
    paths = lab_paths(root)
    wanted = str(candidate_id or "").strip()
    rows = _load_candidates(paths["candidates"])
    target = next((row for row in rows if str(row.get("candidate_id")) == wanted), None)
    if target is None:
        return False, "후보를 찾을 수 없음"
    if str(target.get("status")) != "SHADOW":
        return False, "SHADOW 상태만 승인할 수 있음"
    params = target.get("params") if isinstance(target.get("params"), dict) else {}
    changed = target.get("params_changed") if isinstance(target.get("params_changed"), dict) else {}
    keys = [key for key in (changed or params) if key in _KEY_BLOCK]
    if not keys:
        return False, "반영할 검증 키가 없음"
    settings_path = paths["settings"]
    if settings_path.is_file():
        original = settings_path.read_text(encoding="utf-8")
        settings = json.loads(original)
    else:
        settings = _read_json(paths["settings_default"], {})
        original = json.dumps(settings, ensure_ascii=False, indent=2)
    if not isinstance(settings, dict):
        return False, "settings.json 형식 오류"
    backup_dir = paths["backups"]
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(_KST).strftime("%Y%m%d_%H%M%S")
    backup = backup_dir / f"settings_{stamp}.json"
    backup.write_text(original, encoding="utf-8")
    for key in keys:
        block = _KEY_BLOCK[key]
        section = settings.get(block)
        if not isinstance(section, dict):
            section = {}
            settings[block] = section
        source = changed if key in changed else params
        section[key] = source[key]
        if key in {"us_sector_weight_morning", "us_sector_weight_pick"}:
            section["us_sector_weight_use_mode"] = True
    tmp = settings_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(settings_path)
    target["status"] = "APPROVED"
    target["approved_at"] = datetime.now(_KST).isoformat(timespec="seconds")
    target["backup"] = backup.name
    _write_json(paths["candidates"], {"updated_at": target["approved_at"], "candidates": rows})
    _append_audit(paths["audit"], {
        "at": target["approved_at"],
        "action": "promote",
        "candidate_id": wanted,
        "keys": keys,
        "backup": backup.name,
    })
    _clear_open_context()
    return True, f"{wanted} 승인 반영 · 백업 {backup.name}"


def rollback_last_promotion(root: Path | None = None) -> tuple[bool, str]:
    paths = lab_paths(root)
    backup_dir = paths["backups"]
    if not backup_dir.is_dir():
        return False, "복구할 백업 없음"
    backups = sorted(backup_dir.glob("settings_*.json"))
    if not backups:
        return False, "복구할 백업 없음"
    latest = backups[-1]
    text = latest.read_text(encoding="utf-8")
    settings_path = paths["settings"]
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = settings_path.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(settings_path)
    stamp = datetime.now(_KST).isoformat(timespec="seconds")
    rows = _load_candidates(paths["candidates"])
    restored_ids: list[str] = []
    for row in rows:
        if str(row.get("backup") or "") == latest.name and str(row.get("status") or "") == "APPROVED":
            row["status"] = "SHADOW"
            restored_ids.append(str(row.get("candidate_id") or ""))
    if restored_ids:
        _write_json(paths["candidates"], {"updated_at": stamp, "candidates": rows})
        report = _read_json(paths["report"], {})
        if isinstance(report, dict):
            for cand in report.get("candidates") or []:
                if isinstance(cand, dict) and str(cand.get("candidate_id") or "") in restored_ids:
                    cand["status"] = "SHADOW"
            _write_json(paths["report"], report)
    _append_audit(paths["audit"], {
        "at": stamp,
        "action": "rollback",
        "backup": latest.name,
        "candidate_ids": restored_ids,
    })
    _clear_open_context()
    return True, f"직전 설정 복구 · {latest.name}"


def status(root: Path | None = None) -> dict[str, Any]:
    paths = lab_paths(root)
    report = _read_json(paths["report"], {})
    cands = _load_candidates(paths["candidates"])
    return {
        "as_of": report.get("as_of") if isinstance(report, dict) else "",
        "sample_count": report.get("sample_count") if isinstance(report, dict) else 0,
        "shadow": [c.get("candidate_id") for c in cands if c.get("status") == "SHADOW"],
        "drift": (report.get("drift") if isinstance(report, dict) else []) or [],
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = (args[0] if args else "status").strip().lower()
    if cmd == "run":
        report = run_lab(notify=True)
        print(report.get("report_text") or json.dumps({"ok": report.get("ok")}, ensure_ascii=False))
        return 0 if report.get("ok") else 1
    if cmd == "status":
        print(json.dumps(status(), ensure_ascii=False))
        return 0
    if cmd == "promote":
        if len(args) < 2:
            print("candidate_id 필요")
            return 1
        ok, msg = promote_candidate(args[1])
        print(msg)
        return 0 if ok else 1
    if cmd == "rollback":
        ok, msg = rollback_last_promotion()
        print(msg)
        return 0 if ok else 1
    print("usage: python -m trading.quant_lab run|status|promote <id>|rollback")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
