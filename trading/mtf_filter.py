"""거래대금 페이스·일봉 MTF(역배열) 진입 필터 — watch_screener / watch_trader 공용.

분봉·조건검색 매수 신호라도 일봉 역배열이거나 당일 거래대금 페이스 미달이면 보류.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from utils.ma import is_daily_reverse_align
from utils.settings import get_entry_guard, get_realtime_timing


@dataclass
class MtfStats:
    pace_pass: int = 0
    pace_fail: int = 0
    pace_sum: float = 0.0
    reverse_hold: int = 0

    @property
    def pace_avg(self) -> float:
        n = self.pace_pass + self.pace_fail
        return self.pace_sum / n if n else 0.0

    def reset(self) -> None:
        self.pace_pass = 0
        self.pace_fail = 0
        self.pace_sum = 0.0
        self.reverse_hold = 0


_stats = MtfStats()
_stats_lock = threading.Lock()
_preempt_count = 0
_preempt_lock = threading.Lock()


def get_mtf_stats() -> MtfStats:
    return _stats


def reset_mtf_stats() -> None:
    with _stats_lock:
        _stats.reset()


def note_preempt_sell() -> None:
    global _preempt_count
    with _preempt_lock:
        _preempt_count += 1


def preempt_sell_count() -> int:
    with _preempt_lock:
        return _preempt_count


def reset_preempt_count() -> None:
    global _preempt_count
    with _preempt_lock:
        _preempt_count = 0


def value_pace(daily: Any, *, now: datetime | None = None) -> float | None:
    """당일 환산 거래대금 / 20일 평균. 계산 불가 시 None."""
    import pandas as pd

    from trading.recm_scoring import intraday_volume_factor

    if daily is None or not isinstance(daily, pd.DataFrame) or daily.empty:
        return None
    if "trade_value" not in daily.columns:
        return None
    now = now or datetime.now()
    hist = daily
    today = None
    if str(daily["date"].iloc[-1]) == now.strftime("%Y%m%d"):
        hist = daily.iloc[:-1]
        today = daily.iloc[-1]
    if len(hist) < 5:
        return None
    avg = float(hist["trade_value"].tail(20).mean())
    if avg <= 0 or today is None:
        return None
    factor = intraday_volume_factor(str(today["date"]), now)
    if factor <= 0:
        return None
    return float(today["trade_value"]) / factor / avg


def closes_from_daily(daily: Any) -> list[float]:
    import pandas as pd

    if daily is None or not isinstance(daily, pd.DataFrame) or daily.empty:
        return []
    return [float(x) for x in daily["close"].astype(float).tolist()]


@dataclass
class EntryTimingCheck:
    ok: bool
    pace: float | None = None
    pace_ok: bool = True
    reverse: bool = False
    reason: str = ""


def check_entry_timing(
    daily: Any,
    *,
    now: datetime | None = None,
    min_pace: float | None = None,
    require_align: bool | None = None,
    record_stats: bool = True,
) -> EntryTimingCheck:
    """페이스·일봉 역배열 검사. ok=False 면 진입 보류."""
    eg = get_entry_guard()
    rt = get_realtime_timing()
    cut = float(eg.get("min_value_pace", 0.5) if min_pace is None else min_pace)
    need_align = bool(rt.get("mtf_require_daily_align", True) if require_align is None else require_align)

    pace = value_pace(daily, now=now)
    pace_ok = True if pace is None else pace >= cut
    closes = closes_from_daily(daily)
    reverse = is_daily_reverse_align(closes) if need_align and closes else False

    if record_stats:
        with _stats_lock:
            if pace is not None:
                _stats.pace_sum += pace
                if pace_ok:
                    _stats.pace_pass += 1
                else:
                    _stats.pace_fail += 1
            if reverse:
                _stats.reverse_hold += 1

    reasons: list[str] = []
    if not pace_ok and pace is not None:
        reasons.append(f"거래대금 페이스 {pace:.2f} < {cut:g}")
    if reverse:
        reasons.append("일봉 MA 역배열(MTF)")
    ok = pace_ok and not reverse
    return EntryTimingCheck(
        ok=ok,
        pace=pace,
        pace_ok=pace_ok,
        reverse=reverse,
        reason=" · ".join(reasons),
    )


def format_timing_report(
    *,
    debounce_blocked: int = 0,
    reverse_hold: int | None = None,
    pace_pass: int | None = None,
    pace_avg: float | None = None,
    preempt_n: int | None = None,
) -> str:
    st = get_mtf_stats()
    rev = st.reverse_hold if reverse_hold is None else reverse_hold
    pp = st.pace_pass if pace_pass is None else pace_pass
    avg = st.pace_avg if pace_avg is None else pace_avg
    preempt = preempt_sell_count() if preempt_n is None else preempt_n
    lines = [
        "====================",
        "[1] 실시간 스트림 매매 타이밍 요약",
        "====================",
        f"* 중복/노이즈 차단: 디바운싱 {debounce_blocked}건 / MTF 역배열 보류 {rev}건",
        f"* 거래대금 페이스 통과: {pp}종목 (평균 페이스 {avg:.2f}배)",
        f"- 선제 분할 청산: 데드크로스+수급이탈 {preempt}건",
        "> 요약: 실시간 허수 돌파 차단 및 추세 이탈 선제 대응 적용",
        "====================",
    ]
    return "\n".join(lines)
