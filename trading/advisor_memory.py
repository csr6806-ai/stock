"""외부 계좌 AI 조언 이력 — 반복 감지·관점 순환·포트폴리오 변화량.

로컬 JSON만 다루며 주문·시세 API를 호출하지 않는다.
저장: config/data/external_advice_history.json (RLock + 임시파일 → os.replace).
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "external_advice_history.json"
_lock = threading.RLock()

_TOKEN = re.compile(r"[0-9A-Za-z가-힣]+")
_STOP = frozenset({"비중", "축소", "검토", "권고", "유지", "종목", "현재", "손실", "수익"})


def history_path() -> Path:
    return _FILE


def set_history_path(path: Path | str) -> None:
    """테스트용 저장 경로 교체."""
    global _FILE
    _FILE = Path(path)


def _history_size(cfg: dict | None = None) -> int:
    if cfg is None:
        try:
            from utils.settings import get_portfolio_advisor

            cfg = get_portfolio_advisor()
        except Exception:
            cfg = {}
    try:
        n = int((cfg or {}).get("advice_history_size", 5) or 5)
    except (TypeError, ValueError):
        n = 5
    return max(1, n)


def _threshold(cfg: dict | None = None) -> float:
    if cfg is None:
        try:
            from utils.settings import get_portfolio_advisor

            cfg = get_portfolio_advisor()
        except Exception:
            cfg = {}
    try:
        return float((cfg or {}).get("repeat_similarity_threshold", 0.55) or 0.55)
    except (TypeError, ValueError):
        return 0.55


def tokenize_advice(text: str | list[str] | None) -> list[str]:
    if isinstance(text, list):
        blob = " ".join(str(x) for x in text)
    else:
        blob = str(text or "")
    out = []
    seen = set()
    for tok in _TOKEN.findall(blob):
        if len(tok) < 2:
            continue
        key = tok.lower() if tok.isascii() else tok
        if key in _STOP or tok in _STOP:
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def calc_advice_similarity(prev: str | list[str] | None, current: str | list[str] | None) -> float:
    """직전 조언 대비 토큰 Jaccard 유사도 (0~1)."""
    a = set(tokenize_advice(prev))
    b = set(tokenize_advice(current))
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def is_repeat(prev: str | list[str] | None, current: str | list[str] | None, cfg: dict | None = None) -> bool:
    return calc_advice_similarity(prev, current) >= _threshold(cfg)


def _empty() -> dict:
    return {}


def _load_unlocked() -> dict:
    path = history_path()
    if not path.is_file():
        return _empty()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty()
    return data if isinstance(data, dict) else _empty()


def _save_unlocked(data: dict) -> None:
    path = history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_account_history(account: str) -> list[dict]:
    with _lock:
        data = _load_unlocked()
        rows = data.get(account) or []
        return [r for r in rows if isinstance(r, dict)]


def last_advice(account: str) -> dict | None:
    rows = load_account_history(account)
    return rows[-1] if rows else None


def record_advice(account: str, entry: dict, *, cfg: dict | None = None) -> list[dict]:
    """계좌 이력에 1건 추가하고 최대 advice_history_size 건만 남긴다."""
    if not account:
        return []
    size = _history_size(cfg)
    bullets = [str(b) for b in (entry.get("bullets") or []) if str(b).strip()]
    row = {
        "ts": str(entry.get("ts") or datetime.now().strftime("%Y-%m-%d %H:%M")),
        "mode": str(entry.get("mode") or "anal"),
        "playbook": str(entry.get("playbook") or ""),
        "total_return_pct": entry.get("total_return_pct"),
        "total_pnl_krw": entry.get("total_pnl_krw"),
        "position_returns": dict(entry.get("position_returns") or {}),
        "position_names": dict(entry.get("position_names") or {}),
        "bullets": bullets,
        "signature_tokens": list(entry.get("signature_tokens") or tokenize_advice(bullets)),
    }
    with _lock:
        data = _load_unlocked()
        rows = [r for r in (data.get(account) or []) if isinstance(r, dict)]
        rows.append(row)
        data[account] = rows[-size:]
        _save_unlocked(data)
        return list(data[account])


def build_delta_from_last_advice(account: str, snapshot: dict | None) -> dict:
    """직전 조언 시점 대비 총수익률·손익·종목 변동."""
    snapshot = snapshot or {}
    prev = last_advice(account)
    empty = {
        "has_prev": False,
        "total_return_pct_delta": 0.0,
        "total_pnl_krw_delta": 0,
        "movers": [],
        "unchanged": False,
    }
    if not prev:
        return empty
    try:
        prev_ret = float(prev.get("total_return_pct") or 0)
    except (TypeError, ValueError):
        prev_ret = 0.0
    try:
        prev_pnl = float(prev.get("total_pnl_krw") or 0)
    except (TypeError, ValueError):
        prev_pnl = 0.0
    try:
        cur_ret = float(snapshot.get("total_return_pct") or 0)
    except (TypeError, ValueError):
        cur_ret = 0.0
    try:
        cur_pnl = float(snapshot.get("total_pnl_krw") or 0)
    except (TypeError, ValueError):
        cur_pnl = 0.0
    ret_delta = cur_ret - prev_ret
    pnl_delta = int(round(cur_pnl - prev_pnl))
    prev_pos = prev.get("position_returns") or {}
    cur_pos = snapshot.get("position_returns") or {}
    names = dict(prev.get("position_names") or {})
    names.update(snapshot.get("position_names") or {})
    movers = []
    max_abs = 0.0
    codes = set(prev_pos) | set(cur_pos)
    for code in codes:
        try:
            before = float(prev_pos.get(code, cur_pos.get(code, 0)) or 0)
            after = float(cur_pos.get(code, before) or 0)
        except (TypeError, ValueError):
            continue
        delta = after - before
        max_abs = max(max_abs, abs(delta))
        if abs(delta) < 0.05:
            continue
        movers.append(
            {
                "code": code,
                "name": names.get(code) or code,
                "delta_pct": round(delta, 2),
            }
        )
    movers.sort(key=lambda m: -abs(m["delta_pct"]))
    unchanged = abs(ret_delta) < 0.3 and max_abs < 1.0
    return {
        "has_prev": True,
        "total_return_pct_delta": round(ret_delta, 2),
        "total_pnl_krw_delta": pnl_delta,
        "movers": movers[:3],
        "unchanged": unchanged,
        "prev_ts": prev.get("ts") or "",
        "prev_playbook": prev.get("playbook") or "",
    }


def select_next_playbook(
    available: list[str] | None,
    history: list[dict] | None,
    *,
    delta: dict | None = None,
    code_playbooks: dict[str, str] | None = None,
    enabled: bool = True,
) -> str:
    """사용 가능 플레이북 중 다음 관점. 직전·2회 연속 사용분을 우선 제외."""
    avail = [p for p in (available or []) if p]
    if not avail:
        return ""
    if not enabled:
        return avail[0]
    hist = [h for h in (history or []) if isinstance(h, dict)]
    recent = [str(h.get("playbook") or "") for h in hist if h.get("playbook")]
    blocked: set[str] = set()
    if recent:
        blocked.add(recent[-1])
    if len(recent) >= 2 and recent[-1] and recent[-1] == recent[-2]:
        blocked.add(recent[-1])

    movers = (delta or {}).get("movers") or []
    mapping = code_playbooks or {}
    preferred_by_move = ""
    for m in movers:
        try:
            mag = abs(float(m.get("delta_pct") or 0))
        except (TypeError, ValueError):
            mag = 0.0
        if mag < 2.0:
            continue
        pb = mapping.get(str(m.get("code") or ""))
        if pb in avail:
            preferred_by_move = pb
            break

    candidates = [p for p in avail if p not in blocked]
    if preferred_by_move and preferred_by_move in candidates:
        return preferred_by_move
    if preferred_by_move and preferred_by_move in avail and not candidates:
        return preferred_by_move
    if candidates:
        return candidates[0]
    # 전부 직전에 쓰였거나 1개뿐이면 가장 오래전에 쓴 플레이북
    last_used: dict[str, int] = {}
    for idx, name in enumerate(recent):
        if name in avail:
            last_used[name] = idx
    unused = [p for p in avail if p not in last_used]
    if unused:
        return unused[0]
    return min(avail, key=lambda p: last_used.get(p, -1))


def build_advice_context(
    account: str,
    snapshot: dict | None,
    bundle: dict | None,
    *,
    mode: str = "anal",
    cfg: dict | None = None,
) -> dict:
    bundle = bundle or {}
    if cfg is None:
        try:
            from utils.settings import get_portfolio_advisor

            cfg = get_portfolio_advisor()
        except Exception:
            cfg = {}
    history = load_account_history(account)
    delta = build_delta_from_last_advice(account, snapshot)
    from trading.loss_min_planner import code_playbook_map

    preferred = select_next_playbook(
        list(bundle.get("available_playbooks") or []),
        history,
        delta=delta,
        code_playbooks=code_playbook_map(bundle),
        enabled=bool((cfg or {}).get("diversity_rotation_enabled", True)),
    )
    prev = history[-1] if history else None
    do_not = []
    if prev:
        do_not = [str(b) for b in (prev.get("bullets") or []) if str(b).strip()]
    return {
        "mode": mode,
        "preferred_playbook": preferred,
        "do_not_repeat": do_not,
        "delta_from_last_advice": delta,
        "repeat_similarity_threshold": _threshold(cfg),
        "last_playbook": (prev or {}).get("playbook") or "",
    }
