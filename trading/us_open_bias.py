"""시초 자동매수용 미국 섹터·대표 종목 방향.

국내 주문·ka* TR 은 다루지 않는다. 등락률은 overseas.sector_map 캐시와 quotes 만 사용한다.
미국 데이터가 없으면 호출 측이 기존 규칙을 유지한다.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime

_DEFAULTS = {
    "enabled": True,
    "window_until": "10:00",
    "tailwind_min_us_pct": 0.8,
    "tailwind_max_gap_pct": 7.0,
    "tailwind_gap_slack_pct": 3.0,
    "max_gap_excess_pct": 3.0,
    "lead_confirm_enabled": False,
    "lead_ticker_floor_pct": -0.5,
    "headwind_us_pct": -1.5,
    "headwind_size_mult": 0.85,
    "queue_release_min_strength": 100.0,
    "open_sort_score_band": 3,
}
_LOCK = threading.Lock()
_CTX = None
_CTX_HOST = ""
_CTX_AT = 0.0
_LOOKUP = None


def load_cfg() -> dict:
    cfg = dict(_DEFAULTS)
    try:
        from utils.settings import _merged_block

        block = _merged_block("us_open_bias")
        if isinstance(block, dict):
            cfg.update(block)
    except Exception:
        pass
    return cfg


def clear_context() -> None:
    """가중치 승인·복구 뒤 시초 조회가 새 설정을 읽도록 캐시를 비운다."""
    global _CTX, _CTX_HOST, _CTX_AT
    with _LOCK:
        _CTX = None
        _CTX_HOST = ""
        _CTX_AT = 0.0


def set_lookup(fn) -> None:
    """테스트용 등락률 조회 대체. None 이면 실제 캐시를 쓴다."""
    global _LOOKUP
    _LOOKUP = fn


def _before(now: datetime, hhmm: str) -> bool:
    try:
        hour, minute = str(hhmm or "10:00").split(":")
        return (now.hour, now.minute) < (int(hour), int(minute))
    except (TypeError, ValueError):
        return now.hour < 10


def in_open_window(now: datetime | None = None, cfg: dict | None = None) -> bool:
    cfg = cfg or load_cfg()
    if not bool(cfg.get("enabled", True)):
        return False
    return _before(now or datetime.now(), str(cfg.get("window_until") or "10:00"))


def _sector_cfg() -> dict:
    try:
        from trading.nextday_pick import _nextday_cfg

        return _nextday_cfg()
    except Exception:
        return {}


def _context(host: str):
    global _CTX, _CTX_HOST, _CTX_AT
    cfg = _sector_cfg()
    ttl = float(cfg.get("us_sector_cache_ttl_sec", 1800) or 1800)
    now = time.time()
    with _LOCK:
        if _CTX is not None and _CTX_HOST == host and now - _CTX_AT <= ttl:
            return _CTX
    from overseas.sector_map import build_context

    ctx = build_context(host, cfg, pick_mode="morning", regime="SIDEWAYS", regime_known=False, sleep_fn=None)
    with _LOCK:
        _CTX = ctx
        _CTX_HOST = host
        _CTX_AT = now
    return ctx


def sector_return_pct(host: str, code: str) -> float | None:
    if _LOOKUP is not None:
        try:
            value = _LOOKUP(code)
        except Exception:
            return None
        if isinstance(value, dict):
            raw = value.get("us_return_pct")
        else:
            raw = value
        try:
            return None if raw is None else float(raw)
        except (TypeError, ValueError):
            return None
    if not host or not code:
        return None
    try:
        from overseas.sector_map import score_stock

        meta = score_stock(code, _context(host))
        raw = meta.get("us_return_pct")
        return None if raw is None else float(raw)
    except Exception as exc:
        print(f"[us-open] 섹터 등락률 조회 실패 {code}: {exc}", flush=True)
        return None


def lead_ticker_return_pct(host: str, code: str) -> float | None:
    if _LOOKUP is not None:
        try:
            value = _LOOKUP(code)
        except Exception:
            return None
        if isinstance(value, dict) and value.get("lead_return_pct") is not None:
            try:
                return float(value["lead_return_pct"])
            except (TypeError, ValueError):
                return None
        return None
    if not host or not code:
        return None
    try:
        ctx = _context(host)
        digits = "".join(ch for ch in str(code) if ch.isdigit()).zfill(6)
        matches = list(ctx.matches_by_kr.get(digits) or [])
        if not matches or not matches[0].us_tickers:
            return None
        symbol = matches[0].us_tickers[0]
        from overseas.sector_map import _cache_path, _load_cache, fetch_ticker_return

        cache = _load_cache(_cache_path(_sector_cfg()))
        cached = (cache.get("tickers") or {}).get(symbol) or {}
        if isinstance(cached, dict) and cached.get("return_pct") is not None:
            return float(cached["return_pct"])
        ret, _stex = fetch_ticker_return(host, symbol, stex_hint=str(cached.get("stex") or ""))
        return None if ret is None else float(ret)
    except Exception as exc:
        print(f"[us-open] 대표 티커 조회 실패 {code}: {exc}", flush=True)
        return None


def tailwind_gap_allows(
    gap_pct: float,
    us_return_pct: float | None,
    *,
    now: datetime | None = None,
    cfg: dict | None = None,
    lead_return_pct: float | None = None,
) -> bool:
    cfg = cfg or load_cfg()
    if not in_open_window(now, cfg):
        return False
    if us_return_pct is None:
        return False
    try:
        gap = float(gap_pct)
        us_ret = float(us_return_pct)
        min_us = float(cfg.get("tailwind_min_us_pct", 0.8))
        max_gap = float(cfg.get("tailwind_max_gap_pct", 7.0))
        slack = float(cfg.get("max_gap_excess_pct", cfg.get("tailwind_gap_slack_pct", 3.0)))
    except (TypeError, ValueError):
        return False
    if us_ret < min_us or gap >= max_gap or gap > us_ret + slack:
        return False
    if bool(cfg.get("lead_confirm_enabled", False)) and lead_return_pct is not None:
        try:
            floor = float(cfg.get("lead_ticker_floor_pct", -0.5))
        except (TypeError, ValueError):
            floor = -0.5
        if float(lead_return_pct) < floor:
            return False
    return True


def open_sort_adjust(score: float, us_return_pct: float | None, cfg: dict | None = None) -> float:
    """점수 차이가 큰 후보는 기존 점수를 유지하고, 가까운 점수만 미국 섹터 방향으로 가른다."""
    cfg = cfg or load_cfg()
    if us_return_pct is None:
        return float(score)
    try:
        band = max(0.0, float(cfg.get("open_sort_score_band", 3)))
    except (TypeError, ValueError):
        band = 3.0
    # 최대 보정은 band/2. 3점 이상 벌어진 점수는 미국 등락만으로 뒤집히지 않는다.
    tilt = max(-band / 2.0, min(band / 2.0, float(us_return_pct) * 0.5))
    return float(score) + tilt


def sort_opening_candidates(candidates: list, host: str, *, held_codes: set[str] | None = None, now: datetime | None = None) -> list:
    cfg = load_cfg()
    if not in_open_window(now, cfg):
        return candidates
    held = held_codes or set()
    slots = [i for i, c in enumerate(candidates) if str(getattr(c, "code", "")) not in held and not getattr(c, "skip", "")]
    movers = [candidates[i] for i in slots]
    decorated = []
    for c in movers:
        us_ret = sector_return_pct(host, str(c.code))
        decorated.append((open_sort_adjust(float(c.score), us_ret, cfg), float(c.score), us_ret or 0.0, float(c.sd_score), float(c.avg_value), c))
    decorated.sort(key=lambda row: row[:5], reverse=True)
    for slot, row in zip(slots, decorated):
        candidates[slot] = row[5]
    for rank, c in enumerate(candidates, 1):
        c.rank = rank
    return candidates


def queue_release_strength(host: str, code: str, default: float, *, now: datetime | None = None) -> float:
    """미국 섹터가 오른 종목만 갭 대기 조기해제 강도 기준을 낮춘다."""
    cfg = load_cfg()
    if not host or not code or not bool(cfg.get("enabled", True)):
        return float(default)
    us_ret = sector_return_pct(host, code)
    if us_ret is None:
        return float(default)
    try:
        min_us = float(cfg.get("tailwind_min_us_pct", 0.8))
        relaxed = float(cfg.get("queue_release_min_strength", 100.0))
    except (TypeError, ValueError):
        return float(default)
    if us_ret < min_us:
        return float(default)
    if bool(cfg.get("lead_confirm_enabled", False)):
        lead = lead_ticker_return_pct(host, code)
        if lead is not None:
            try:
                floor = float(cfg.get("lead_ticker_floor_pct", -0.5))
            except (TypeError, ValueError):
                floor = -0.5
            if lead < floor:
                return float(default)
    return min(float(default), relaxed)


def headwind_size_mult(host: str, code: str, *, now: datetime | None = None, held: bool = False) -> float:
    cfg = load_cfg()
    if held or not in_open_window(now, cfg):
        return 1.0
    us_ret = sector_return_pct(host, code)
    if us_ret is None:
        return 1.0
    try:
        floor = float(cfg.get("headwind_us_pct", -1.5))
        mult = float(cfg.get("headwind_size_mult", 0.85))
    except (TypeError, ValueError):
        return 1.0
    if us_ret > floor:
        return 1.0
    return max(0.0, min(1.0, mult))


def gap_allows_for_code(
    host: str,
    code: str,
    gap_pct: float,
    *,
    now: datetime | None = None,
    us_return_pct: float | None = None,
) -> bool:
    cfg = load_cfg()
    if not in_open_window(now, cfg):
        return False
    us_ret = us_return_pct if us_return_pct is not None else sector_return_pct(host, code)
    lead = None
    if bool(cfg.get("lead_confirm_enabled", False)):
        lead = lead_ticker_return_pct(host, code)
    return tailwind_gap_allows(gap_pct, us_ret, now=now, cfg=cfg, lead_return_pct=lead)
