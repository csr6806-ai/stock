"""매도 후 재매수 쿨다운."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

from utils.settings import get_sell_cooldown_hours

_TIMES_FILE = (
    Path(__file__).resolve().parent.parent / "config" / "data" / "sell_cooldown_times.json"
)
_lock = threading.Lock()


def _normalize_stk_cd(raw: str) -> str:
    value = str(raw).strip()
    if len(value) >= 7 and value[0].isalpha():
        return value[1:7]
    if value.isdigit():
        return value.zfill(6)
    return value[-6:] if len(value) > 6 else value


def _load_times() -> dict[str, str]:
    if not _TIMES_FILE.exists():
        return {}
    try:
        with _TIMES_FILE.open(encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def _save_times(data: dict[str, str]) -> None:
    _TIMES_FILE.parent.mkdir(parents=True, exist_ok=True)
    with _TIMES_FILE.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def record_sell(stk_cd: str) -> None:
    """매도 주문 접수 성공 시 호출."""
    hours = get_sell_cooldown_hours()
    if hours <= 0:
        return
    code = _normalize_stk_cd(stk_cd)
    if not code:
        return
    with _lock:
        times = _load_times()
        times[code] = datetime.now().isoformat(timespec="seconds")
        _save_times(times)


_LOSS_FILE = _TIMES_FILE.with_name("loss_sell_dates.json")


def record_loss_sell(stk_cd: str) -> None:
    """손실 매도 접수 시 호출 — entry_guard 가 loss_reentry_days 영업일 동안 재매수를 막는다."""
    code = _normalize_stk_cd(stk_cd)
    if not code:
        return
    with _lock:
        data: dict[str, str] = {}
        if _LOSS_FILE.exists():
            try:
                data = json.loads(_LOSS_FILE.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                data = {}
        data[code] = datetime.now().strftime("%Y%m%d")
        _LOSS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _LOSS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def last_loss_sell_day(stk_cd: str) -> str | None:
    """마지막 손실 매도일 (YYYYMMDD) 또는 None."""
    code = _normalize_stk_cd(stk_cd)
    if not code or not _LOSS_FILE.exists():
        return None
    with _lock:
        try:
            data = json.loads(_LOSS_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
    day = data.get(code) if isinstance(data, dict) else None
    return str(day) if day else None


def buy_block_reason(stk_cd: str) -> str | None:
    """매수 불가 시 사용자 메시지, 가능하면 None."""
    hours = get_sell_cooldown_hours()
    if hours <= 0:
        return None

    code = _normalize_stk_cd(stk_cd)
    if not code:
        return None

    with _lock:
        times = _load_times()
        raw = times.get(code)
    if not raw:
        return None

    try:
        sold_at = datetime.fromisoformat(raw)
    except ValueError:
        return None

    until = sold_at + timedelta(hours=hours)
    now = datetime.now()
    if now >= until:
        return None

    remaining = until - now
    total_sec = int(remaining.total_seconds())
    if total_sec < 60:
        left = f"{total_sec}초"
    elif total_sec < 3600:
        left = f"{total_sec // 60}분"
    else:
        h = total_sec // 3600
        m = (total_sec % 3600) // 60
        left = f"{h}시간 {m}분" if m else f"{h}시간"

    return (
        f"{code} 종목은 매도 후 {hours:g}시간 쿨다운 중입니다. "
        f"약 {left} 후 매수 가능합니다."
    )
