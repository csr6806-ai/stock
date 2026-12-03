"""watch real 복기용 jsonl — CSV signal_log 표본을 부풀리지 않음.

  logs/review/external_snapshots.jsonl  — eval/anal 장중 스냅샷
  logs/review/external_advisor.jsonl    — AI bullets / SKIP
  logs/review/external_pulse.jsonl      — 리스크 펄스 이벤트
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

from utils.settings import get_watch_real_log

_REVIEW = Path(__file__).resolve().parent.parent / "logs" / "review"
_SNAPSHOTS = _REVIEW / "external_snapshots.jsonl"
_ADVISOR = _REVIEW / "external_advisor.jsonl"
_PULSE = _REVIEW / "external_pulse.jsonl"
_lock = threading.Lock()


def _append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in text.splitlines():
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


def _ts_day(row: dict) -> str:
    ts = str(row.get("ts") or "")
    if len(ts) >= 10:
        return ts[:10]
    return str(row.get("date") or "")


def log_external_snapshot(pf, *, mode: str = "eval", rows=None) -> None:
    """eval/anal 스냅샷. rows(AccountAnalysis.rows) 있으면 score·action·floor 포함."""
    cfg = get_watch_real_log()
    if not cfg.get("intraday_jsonl", True):
        return
    now = datetime.now()
    by_code = {}
    if rows:
        for r in rows:
            p = r.position
            g = getattr(r, "missed_guide", None)
            by_code[p.holding.code] = {
                "score": getattr(r, "total_score", None),
                "action": getattr(getattr(r, "action", None), "label", "") or "",
                "action_kind": getattr(getattr(r, "action", None), "kind", "") or "",
                "floor": int(g.final_floor_price) if g and g.final_floor_price else 0,
                "rebound": int(g.rebound_target_price) if g and g.rebound_target_price else 0,
                "weight": round(float(getattr(r, "weight_pct", 0) or 0), 2),
            }
    for p in pf.evaluated:
        code = p.holding.code
        extra = by_code.get(code) or {}
        weight = extra.get("weight")
        if weight is None:
            weight = round(pf.weight_pct(p), 2)
        row = {
            "ts": now.isoformat(timespec="seconds"),
            "hhmm": now.strftime("%H:%M"),
            "date": now.strftime("%Y-%m-%d"),
            "mode": mode,
            "account": pf.account,
            "code": code,
            "name": p.holding.name,
            "price": p.price,
            "qty": p.holding.qty,
            "avg": round(p.holding.avg_price, 4),
            "pnl_pct": round(p.return_pct, 2),
            "weight": weight,
        }
        if extra.get("score") is not None:
            row["score"] = extra["score"]
        if extra.get("action"):
            row["action"] = extra["action"]
            row["action_kind"] = extra.get("action_kind") or ""
        if extra.get("floor"):
            row["floor"] = extra["floor"]
        if extra.get("rebound"):
            row["rebound"] = extra["rebound"]
        _append_jsonl(_SNAPSHOTS, row)


def log_advisor_result(account: str, mode: str, result) -> None:
    cfg = get_watch_real_log()
    if not cfg.get("advisor_jsonl", True):
        return
    _append_jsonl(
        _ADVISOR,
        {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "date": datetime.now().strftime("%Y-%m-%d"),
            "account": account,
            "mode": mode,
            "skipped": getattr(result, "skipped", "") or "",
            "bullets": list(getattr(result, "bullets", None) or []),
            "model": getattr(result, "model", "") or "",
        },
    )


def log_pulse_alerts(account: str, mode: str, alerts: list[str]) -> None:
    """리스크 펄스 이벤트. alerts 비면 기록 안 함."""
    if not alerts:
        return
    cfg = get_watch_real_log()
    if not cfg.get("pulse_jsonl", True):
        return
    now = datetime.now()
    _append_jsonl(
        _PULSE,
        {
            "ts": now.isoformat(timespec="seconds"),
            "hhmm": now.strftime("%H:%M"),
            "date": now.strftime("%Y-%m-%d"),
            "account": account,
            "mode": mode,
            "alerts": list(alerts),
        },
    )


def read_snapshots(*, days: int = 30, account: str | None = None) -> list[dict]:
    cutoff = (datetime.now() - timedelta(days=max(0, days - 1))).strftime("%Y-%m-%d")
    out = []
    for row in _read_jsonl(_SNAPSHOTS):
        day = _ts_day(row)
        if day and day < cutoff:
            continue
        if account and str(row.get("account") or "") != account:
            continue
        out.append(row)
    return out


def read_pulses(*, days: int = 7, account: str | None = None, limit: int = 50) -> list[dict]:
    cutoff = (datetime.now() - timedelta(days=max(0, days - 1))).strftime("%Y-%m-%d")
    out = []
    for row in _read_jsonl(_PULSE):
        day = _ts_day(row)
        if day and day < cutoff:
            continue
        if account and str(row.get("account") or "") != account:
            continue
        out.append(row)
    return out[-max(1, limit) :]


def read_advisor(*, days: int = 7, account: str | None = None) -> list[dict]:
    cutoff = (datetime.now() - timedelta(days=max(0, days - 1))).strftime("%Y-%m-%d")
    out = []
    for row in _read_jsonl(_ADVISOR):
        day = _ts_day(row)
        if day and day < cutoff:
            continue
        if account and str(row.get("account") or "") != account:
            continue
        out.append(row)
    return out


def _weighted_pnl(rows: list[dict]) -> float | None:
    pairs = []
    for r in rows:
        try:
            w = float(r.get("weight"))
            p = float(r.get("pnl_pct"))
        except (TypeError, ValueError):
            continue
        pairs.append((w, p))
    total = sum(w for w, _ in pairs)
    if not total:
        return None
    return sum(w * p for w, p in pairs) / total


def format_day_digest(day: str | None = None, account: str | None = None) -> str:
    """당일(또는 day) snapshots·pulse·advisor 요약. 계좌 없으면 전 계좌."""
    day = day or datetime.now().strftime("%Y-%m-%d")
    snaps = [r for r in read_snapshots(days=2, account=account) if _ts_day(r) == day]
    pulses = [r for r in read_pulses(days=2, account=account, limit=200) if _ts_day(r) == day]
    advisors = [r for r in read_advisor(days=2, account=account) if _ts_day(r) == day]

    accounts = sorted(
        {
            *(str(r.get("account") or "") for r in snaps if r.get("account")),
            *(str(r.get("account") or "") for r in pulses if r.get("account")),
            *(str(r.get("account") or "") for r in advisors if r.get("account")),
        }
    )
    if account:
        accounts = [account] if account in accounts or snaps or pulses or advisors else [account]

    lines = [f"watch real EOD {day}"]
    if not accounts:
        lines.append("* 당일 기록 없음")
        return "\n".join(lines)

    for acc in accounts:
        a_snaps = [r for r in snaps if r.get("account") == acc]
        a_pulses = [r for r in pulses if r.get("account") == acc]
        a_adv = [r for r in advisors if r.get("account") == acc]
        # 계좌별 마지막 hhmm 스냅샷 묶음으로 가중 PnL
        last_hhmm = ""
        if a_snaps:
            last_hhmm = max(str(r.get("hhmm") or "") for r in a_snaps)
        last_rows = [r for r in a_snaps if str(r.get("hhmm") or "") == last_hhmm] if last_hhmm else []
        # 종목당 최신 1건
        by_code: dict[str, dict] = {}
        for r in sorted(last_rows, key=lambda x: str(x.get("ts") or "")):
            if r.get("code"):
                by_code[str(r["code"])] = r
        w = _weighted_pnl(list(by_code.values()))
        pnl_txt = f"{w:+.1f}%" if w is not None else "-"
        n_pulse = sum(len(r.get("alerts") or []) for r in a_pulses)
        bullets = []
        for r in a_adv[-2:]:
            bullets.extend(list(r.get("bullets") or [])[:2])
        lines.append(
            f"* {acc}: 가중 PnL {pnl_txt} · 스냅샷 {len(a_snaps)}행 · 펄스 {n_pulse}건 · AI {len(a_adv)}회"
            + (f" · 최종 {last_hhmm}" if last_hhmm else "")
        )
        if n_pulse:
            recent_alerts = []
            for r in a_pulses[-3:]:
                recent_alerts.extend(list(r.get("alerts") or [])[:2])
            for a in recent_alerts[:4]:
                lines.append(f"  - {a}")
        for b in bullets[:3]:
            lines.append(f"  > AI: {b}")
        # anal 액션 요약
        actions = [r for r in by_code.values() if r.get("action")]
        if actions:
            top = sorted(actions, key=lambda r: float(r.get("pnl_pct") or 0))[:2]
            for r in top:
                lines.append(
                    f"  · {r.get('name') or r.get('code')} {float(r.get('pnl_pct') or 0):+.1f}% → {r.get('action')}"
                )
    return "\n".join(lines)


def format_recent_pulses(account: str, *, limit: int = 10) -> str:
    rows = read_pulses(days=14, account=account, limit=max(1, limit))
    if not rows:
        return f"[{account}] 펄스 기록 없음\n> watch real 실행·스케줄 시 골든타임·방어선 등 변경분만 저장"
    lines = [f"[{account}] 최근 펄스 {len(rows)}건"]
    for r in reversed(rows):
        ts = str(r.get("hhmm") or r.get("ts") or "")[:16]
        mode = r.get("mode") or ""
        for a in r.get("alerts") or []:
            lines.append(f"* {ts} [{mode}] {a}")
    return "\n".join(lines[: 2 + limit * 2])


def format_account_log(account: str, *, days: int = 1) -> str:
    days = max(1, min(14, int(days)))
    day_list = [
        (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)
    ]
    lines = [f"[{account}] watch real 로그 {days}일"]
    any_row = False
    for day in day_list:
        block = format_day_digest(day, account)
        # format_day_digest 첫 줄은 제목 — 계좌 블록만
        body = "\n".join(block.splitlines()[1:])
        if "당일 기록 없음" in body and days > 1:
            continue
        any_row = True
        lines.append(f"— {day} —")
        lines.append(body)
    if not any_row:
        lines.append("* 기록 없음")
    return "\n".join(lines)
