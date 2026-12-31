"""내일의 매수 후보 — 장 마감 후 조건검색 종목 전체에 analyze(주포 60일 평단가 지지선 포함)를 적용해 상위 N개 선정.

순위: 주포 지지선 가점(+) 종목 우선 → 종합 점수 → 주포 지지선 점수.
조건검색 결과가 max_scan_stocks(기본 60)를 넘으면 검색식별 최소 쿼터와 다중 포착 우선으로 공정 선별한다 (종목당 TR 7회 · 약 5초).
시초가 갭 필터는 익일 장전(morning)에서 적용 — 장 마감 리포트에는 후보·교체 현황만 요약한다.

추천 슬롯: 보유 종목·섹터 한도·이벤트 캘린더·약세/패닉 시황을 pick_filter 로 반영한다.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from api.ka10172 import fetch_condition_hits, fetch_condition_stocks
from trading.gap_queue import format_gap_filter_report
from trading.kiwoom_tr_manager import FlowData, fetch_flow_data
from trading.smart_score import SmartScore, calculate_smart_score, score_breakdown_lines, support_watch
from trading.swap_rebalance import BuyRow, holdings_from_portfolio, propose_rebalance_swaps
from utils.condition_names import condition_label, condition_name
from utils.tg_format import POSITIVE_MIN, bold, esc, italic, level_icon, under

MAX_STOCKS = 60
_OTHERS_SHOWN = 7
_EVENT_CALENDAR = Path(__file__).resolve().parent.parent / "config" / "data" / "event_calendar.json"
_PICK_FILTER_DEFAULTS = {
    "exclude_held_in_pick": True,
    "respect_sector_cap": True,
    "event_calendar_enabled": True,
    "event_high_impact_top_n_cap": 2,
    "bear_regime_score_bonus": 10,
    "bear_regime_top_n_cap": 2,
}
_HIGH_IMPACT_TYPES = frozenset(
    {"EARNINGS", "RATE", "CPI", "FOMC", "MACRO", "INDEX", "PIPELINE", "GUIDANCE"}
)
_MACRO_KEYS = frozenset({"macro", "MARKET", "_macro", "market"})
_RANK_DEFAULTS = {
    "use_composite_rank_key": True,
    "leader_bonus_per_pt": 1.0,
    "leader_bonus_cap": 8.0,
    "min_avg_value_krw": 0,
    "stock_event_warn_penalty": 0,
    "pick_history_log_enabled": True,
    "max_scan_stocks": 60,
    "per_seq_min_quota": 4,
    "multi_cond_bonus_per_extra": 2.0,
    "multi_cond_bonus_cap": 6.0,
    "morning_history_log_enabled": True,
    "morning_continuity_tag_enabled": True,
    "us_sector_enabled": True,
    "us_sector_map_path": "config/data/us_kr_sector_mapping.xlsx",
    "us_sector_weight_morning": 0.55,
    "us_sector_weight_pick": 0.50,
    "us_sector_weight_by_regime": {"BULL": 0.55, "SIDEWAYS": 0.50, "BEAR": 0.60},
    "us_sector_return_scale": 10.0,
    "us_sector_min_score": {"BULL": 45.0, "SIDEWAYS": 50.0, "BEAR": 55.0},
    "us_sector_headwind_penalty": {"BULL": 5.0, "SIDEWAYS": 7.0, "BEAR": 10.0},
    "us_sector_corr_mult": {"상": 1.0, "중": 0.8, "하": 0.5},
    "us_sector_cache_ttl_sec": 1800,
    "us_sector_max_stale_hours": 12,
    "us_lead_blend_enabled": True,
    "us_lead_blend_weight": 0.30,
    "us_morning_ok_relax_pts": 3,
    "us_morning_ok_min_us_pct": 1.0,
    "us_align_bonus_pts": 2.0,
    "lag_bonus_pts": 0.0,
    "tailwind_bonus_high": 0.0,
}
_HISTORY_PATH = Path(__file__).resolve().parent.parent / "logs" / "nextday_pick" / "pick_history.jsonl"
_HISTORY_LOCK = threading.Lock()


class MarketClosedError(RuntimeError):
    """오늘 거래 데이터가 없음 (휴장일)."""


@dataclass
class PickResult:
    cond_seq: str
    cond_name: str
    found: int
    ranked: list[tuple[FlowData, SmartScore]] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: int = 0
    run_at: datetime = field(default_factory=datetime.now)
    markets: dict = field(default_factory=dict)  # recmsd 시황 브리핑용 MarketStatus
    swap_lines: list[str] = field(default_factory=list)
    excluded_held: list[str] = field(default_factory=list)
    excluded_sector: list[str] = field(default_factory=list)
    event_warnings: list[str] = field(default_factory=list)
    regime_note: str = ""
    ok_min_score: int = POSITIVE_MIN
    effective_top_n: int | None = None
    cond_hits_raw: int = 0
    cond_hits_unique: int = 0
    excluded_liquidity: list[tuple[str, str]] = field(default_factory=list)
    stock_event_flags: dict[str, list[str]] = field(default_factory=dict)
    strategy_tags: dict[str, str] = field(default_factory=dict)
    primary_cond: dict[str, str] = field(default_factory=dict)
    seqs: list[str] = field(default_factory=list)
    seq_stats: list[dict] = field(default_factory=list)
    unique_n: int = 0
    analyzed_n: int = 0
    dropped_by_cap: int = 0
    multi_hit_n: int = 0
    hit_seqs: dict[str, list[str]] = field(default_factory=dict)
    pick_mode: str = "nextday"
    us_regime: str = "SIDEWAYS"
    us_weight: float = 0.0
    us_sectors_ok: int = 0
    us_sectors_total: int = 0
    us_sectors_fallback: int = 0
    us_as_of: str = ""
    us_sector_by_code: dict[str, dict] = field(default_factory=dict)


def _nextday_cfg() -> dict:
    cfg = dict(_RANK_DEFAULTS)
    try:
        from utils.settings import _merged_block

        block = _merged_block("nextday_pick")
        if isinstance(block, dict):
            cfg.update(block)
    except Exception:
        pass
    return cfg


def _leader_pts(score: SmartScore) -> int:
    try:
        return max(0, int(score.points("leader") or 0))
    except Exception:
        return 0


def _multi_cond_bonus(hit_count: int, cfg: dict | None = None) -> float:
    """2개 이상 검색식 동시 포착 가점. 원점수·OK 기준에는 쓰지 않는다."""
    cfg = cfg or _nextday_cfg()
    try:
        per = max(0.0, float(cfg.get("multi_cond_bonus_per_extra", 2.0)))
    except (TypeError, ValueError):
        per = 2.0
    try:
        cap = max(0.0, float(cfg.get("multi_cond_bonus_cap", 6.0)))
    except (TypeError, ValueError):
        cap = 6.0
    extra = max(0, int(hit_count or 0) - 1)
    return min(extra * per, cap)


def _compute_rank_score(
    score: SmartScore,
    cfg: dict | None = None,
    *,
    event_penalty: float = 0.0,
    hit_count: int = 1,
    us_meta: dict | None = None,
) -> float:
    cfg = cfg or _nextday_cfg()
    try:
        per = max(0.0, float(cfg.get("leader_bonus_per_pt", 1.0)))
    except (TypeError, ValueError):
        per = 1.0
    try:
        cap = max(0.0, float(cfg.get("leader_bonus_cap", 8.0)))
    except (TypeError, ValueError):
        cap = 8.0
    bonus = min(_leader_pts(score) * per, cap)
    try:
        pen = max(0.0, float(event_penalty or 0.0))
    except (TypeError, ValueError):
        pen = 0.0
    kr_rank_score = float(score.total) + bonus - pen + _multi_cond_bonus(hit_count, cfg)
    if not us_meta:
        return kr_rank_score
    try:
        weight = float(us_meta.get("w_us") or 0.0)
    except (TypeError, ValueError):
        weight = 0.0
    if weight <= 0:
        return kr_rank_score
    from overseas.sector_map import blend_rank_score

    penalty = float(us_meta.get("headwind_penalty") or 0.0) if us_meta.get("headwind") else 0.0
    blended = blend_rank_score(
        kr_rank_score,
        float(us_meta.get("effective_us_score") or 50.0),
        weight,
        headwind_penalty=penalty,
    )
    try:
        bonus = max(0.0, float(us_meta.get("align_bonus") or 0.0))
    except (TypeError, ValueError):
        bonus = 0.0
    return blended + bonus + _quant_extra_bonus(us_meta, cfg)


def _quant_extra_bonus(us_meta: dict, cfg: dict) -> float:
    """승인된 퀀트 랩 보너스. 기본값 0이면 기존 점수와 같다."""
    extra = 0.0
    try:
        lag_pts = max(0.0, float(cfg.get("lag_bonus_pts", 0.0) or 0.0))
    except (TypeError, ValueError):
        lag_pts = 0.0
    try:
        tail_pts = max(0.0, float(cfg.get("tailwind_bonus_high", 0.0) or 0.0))
    except (TypeError, ValueError):
        tail_pts = 0.0
    us_ret = us_meta.get("us_return_pct")
    lead = us_meta.get("lead_return_pct")
    try:
        if lag_pts and us_ret is not None and lead is not None and float(us_ret) > 0 and float(lead) < float(us_ret):
            extra += lag_pts
    except (TypeError, ValueError):
        pass
    try:
        if tail_pts and us_ret is not None and float(us_ret) >= 0.8 and not us_meta.get("headwind"):
            extra += tail_pts
    except (TypeError, ValueError):
        pass
    return extra


def _rank_key(
    item: tuple[FlowData, SmartScore],
    *,
    cfg: dict | None = None,
    event_penalty: float = 0.0,
    hit_count: int = 1,
    us_meta: dict | None = None,
) -> tuple:
    score = item[1]
    leader_pts = _leader_pts(score)
    cfg = cfg or _nextday_cfg()
    if not bool(cfg.get("use_composite_rank_key", True)) and not us_meta:
        return (leader_pts > 0, score.total, leader_pts)
    rank_score = _compute_rank_score(
        score, cfg, event_penalty=event_penalty, hit_count=hit_count, us_meta=us_meta
    )
    return (rank_score, float(score.total), leader_pts)


def _us_regime_label(markets, bear: bool) -> tuple[str, bool]:
    if bear:
        return "BEAR", True
    if not markets:
        return "SIDEWAYS", False
    for market in markets.values():
        state = getattr(market, "state", "")
        if callable(state):
            try:
                state = state()
            except Exception:
                state = ""
        if str(state) == "Strong Bull":
            return "BULL", True
    return "SIDEWAYS", True


def _prepare_us_sector(host: str, cfg: dict, *, pick_mode: str, markets, bear: bool):
    """매핑·미국 섹터 시세를 한 번 준비한다. 실패해도 추천은 국내 점수로 이어간다."""
    if not bool(cfg.get("us_sector_enabled", False)):
        return None
    regime, known = _us_regime_label(markets, bear)
    try:
        from overseas.sector_map import build_context
        import time

        return build_context(
            host,
            cfg,
            pick_mode="morning" if pick_mode == "morning" else "nextday",
            regime=regime,
            sleep_fn=time.sleep,
            regime_known=known,
        )
    except Exception as exc:
        print(f"[pick] 미국 섹터 준비 실패 (국내 점수 유지): {exc}", flush=True)
        return None


def _us_meta_for(code: str, ctx, cfg: dict) -> dict:
    from overseas.sector_map import align_bonus_pts, apply_headwind, score_stock

    meta = apply_headwind(score_stock(code, ctx), cfg, ctx.regime)
    meta["align_bonus"] = align_bonus_pts(meta, cfg)
    return meta


def _pick_filter_cfg() -> dict:
    try:
        from utils.settings import get_pick_filter

        return get_pick_filter()
    except Exception:
        return dict(_PICK_FILTER_DEFAULTS)


def _sector_limits() -> tuple[int, float]:
    try:
        from utils.settings import get_portfolio_risk

        pr = get_portfolio_risk()
        return int(pr.get("sector_max_count", 3)), float(pr.get("sector_hard_pct", 30.0))
    except Exception:
        return 3, 30.0


def _resolve_sector(code: str, sector_of: Callable[[str], str] | None = None) -> str:
    if sector_of is not None:
        raw = sector_of(code)
    else:
        try:
            from trading.portfolio_manager import stock_sector

            raw = stock_sector(code)
        except Exception:
            raw = ""
    sector = str(raw or "").strip()
    return sector if sector else "기타"


def _portfolio_snapshot(host: str, portfolio=None, *, sector_of: Callable[[str], str] | None = None):
    """(held_codes, held_sector_counts, held_sector_pct, portfolio). Fail-open."""
    pf = portfolio
    if pf is None:
        try:
            from trading.portfolio_manager import try_portfolio

            pf = try_portfolio(host, refresh=False)
        except Exception as exc:
            print(f"[pick] 포트폴리오 스냅샷 실패 (fail-open): {exc}", flush=True)
            pf = None
    if pf is None:
        return set(), {}, {}, None

    held = set(pf.positions.keys())
    counts: dict[str, int] = {}
    values: dict[str, int] = {}
    for code, pos in pf.positions.items():
        sector = _resolve_sector(code, sector_of)
        if sector == "기타":
            continue
        counts[sector] = counts.get(sector, 0) + 1
        values[sector] = values.get(sector, 0) + int(getattr(pos, "evaluation", 0) or 0)
    assets = int(getattr(pf, "market_assets", 0) or 0)
    pct = {s: (v / assets * 100.0) for s, v in values.items()} if assets > 0 else {}
    return held, counts, pct, pf


def filter_ranked_by_portfolio(
    ranked: list[tuple[FlowData, SmartScore]],
    *,
    held_codes: set[str] | None = None,
    held_sector_counts: dict[str, int] | None = None,
    held_sector_pct: dict[str, float] | None = None,
    exclude_held: bool = True,
    respect_sector_cap: bool = True,
    sector_max_count: int = 3,
    sector_hard_pct: float = 30.0,
    sector_of: Callable[[str], str] | None = None,
) -> tuple[list[tuple[FlowData, SmartScore]], list[str], list[str]]:
    """보유·섹터 한도 반영. 기타/미확인 섹터는 한도 미적용. ranked 는 이미 점수순이어야 한다."""
    held_codes = held_codes or set()
    held_sector_counts = held_sector_counts or {}
    held_sector_pct = held_sector_pct or {}
    kept: list[tuple[FlowData, SmartScore]] = []
    excluded_held: list[str] = []
    excluded_sector: list[str] = []
    picked_counts: dict[str, int] = {}

    for data, score in ranked:
        code = data.stk_cd
        label = f"{data.stk_nm}({code})" if data.stk_nm else code
        if exclude_held and code in held_codes:
            excluded_held.append(label)
            continue
        sector = _resolve_sector(code, sector_of)
        if respect_sector_cap and sector != "기타":
            count_after = held_sector_counts.get(sector, 0) + picked_counts.get(sector, 0)
            pct_hit = held_sector_pct.get(sector, 0.0) >= float(sector_hard_pct)
            if count_after >= int(sector_max_count) or pct_hit:
                excluded_sector.append(f"{label}[{sector}]")
                continue
            picked_counts[sector] = picked_counts.get(sector, 0) + 1
        kept.append((data, score))
    return kept, excluded_held, excluded_sector


def _event_date(raw: object) -> date | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _iter_calendar_events(raw) -> list[dict]:
    items: list[dict] = []
    if isinstance(raw, list):
        for row in raw:
            if isinstance(row, dict):
                items.append(row)
        return items
    if not isinstance(raw, dict):
        return items
    for key, val in raw.items():
        if not isinstance(val, list):
            continue
        for row in val:
            if not isinstance(row, dict):
                continue
            entry = dict(row)
            if key in _MACRO_KEYS:
                entry.setdefault("impact", entry.get("impact") or "HIGH")
                entry.setdefault("event_type", entry.get("event_type") or "MACRO")
            items.append(entry)
    return items


def _check_upcoming_events(target: date | set[date] | list[date], *, path: Path | None = None) -> list[str]:
    """event_calendar.json 에서 날짜가 일치하는 이벤트를 경고 문자열로 반환. 파일 없거나 파싱 실패 시 []."""
    if isinstance(target, date):
        dates = {target}
    else:
        dates = {d for d in target if isinstance(d, date)}
    if not dates:
        return []
    cal_path = path or _EVENT_CALENDAR
    try:
        raw = json.loads(cal_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []

    warnings: list[str] = []
    seen: set[str] = set()
    for ev in _iter_calendar_events(raw):
        ev_date = _event_date(ev.get("date"))
        if ev_date is None or ev_date not in dates:
            continue
        status = str(ev.get("status") or "UPCOMING").strip().upper()
        if status and status not in ("UPCOMING", "SCHEDULED", ""):
            # RELEASED 등은 당일 매크로 주의에서 제외 (이미 반영된 재료)
            if status == "RELEASED":
                continue
        etype = str(ev.get("event_type") or "OTHER").strip().upper() or "OTHER"
        impact_raw = str(ev.get("impact") or "").strip().upper()
        if impact_raw in ("HIGH", "H"):
            impact = "HIGH"
        elif etype in _HIGH_IMPACT_TYPES:
            impact = "HIGH"
        else:
            impact = impact_raw or "MED"
        title = str(ev.get("title") or etype).strip() or etype
        key = f"{ev_date.isoformat()}|{title}"
        if key in seen:
            continue
        seen.add(key)
        warnings.append(f"[{impact}] {title} ({ev_date.isoformat()})")
        if len(warnings) >= 12:
            break
    return warnings


def nextday_event_dates(run_at: datetime | None = None) -> set[date]:
    """익일~+3일 및 다음 평일 (휴장·주말 완충)."""
    base = (run_at or datetime.now()).date()
    out: set[date] = set()
    for i in range(1, 4):
        out.add(base + timedelta(days=i))
    nxt = base + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    out.add(nxt)
    return out


def _norm_code(code: str) -> str:
    text = str(code or "").strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    return (digits or text).zfill(6) if text else ""


def _avg_value_of(data) -> float | None:
    raw = getattr(data, "avg_value", None)
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value != value or value <= 0:
        return None
    return value


def _filter_liquidity(ranked, cfg: dict) -> tuple[list, list[tuple[str, str]]]:
    try:
        min_avg = max(0, int(cfg.get("min_avg_value_krw", 0) or 0))
    except (TypeError, ValueError):
        min_avg = 0
    if min_avg <= 0:
        return list(ranked), []
    kept = []
    excluded: list[tuple[str, str]] = []
    for data, score in ranked:
        value = _avg_value_of(data)
        if value is None:
            kept.append((data, score))
            continue
        if value < min_avg:
            excluded.append((str(data.stk_cd), str(data.stk_nm or data.stk_cd)))
            continue
        kept.append((data, score))
    return kept, excluded


def _load_calendar_events(path: Path | None = None) -> list[dict]:
    cal_path = path or _EVENT_CALENDAR
    try:
        raw = json.loads(cal_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, TypeError, ValueError):
        return []
    return _iter_calendar_events(raw)


def _match_stock_events(ranked, events, *, dates: set[date] | None = None) -> dict[str, list[str]]:
    codes = {_norm_code(data.stk_cd) for data, _ in ranked}
    flags: dict[str, list[str]] = {}
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        status = str(ev.get("status") or "UPCOMING").strip().upper()
        if status == "RELEASED":
            continue
        etype = str(ev.get("event_type") or "").strip().upper()
        impact = str(ev.get("impact") or "").strip().upper()
        high = impact in ("HIGH", "H") or etype in _HIGH_IMPACT_TYPES
        if not high:
            continue
        code = _norm_code(str(ev.get("code") or ""))
        if not code or code not in codes:
            continue
        ev_date = _event_date(ev.get("date"))
        if dates is not None and (ev_date is None or ev_date not in dates):
            continue
        title = str(ev.get("title") or etype or "이벤트").strip()
        when = ev_date.isoformat() if ev_date else ""
        flags.setdefault(code, []).append(f"{title} ({when})" if when else title)
    return flags


def _seq_name(seq: str) -> str:
    try:
        return condition_name(seq) or f"조건식 {seq}번"
    except Exception:
        return f"조건식 {seq}번"


def _label_for_seqs(cond_seq: str, seqs: list[str]) -> str:
    try:
        from api.condition_catalog import condition_labels

        return condition_labels(seqs)
    except Exception:
        return str(cond_seq)


def _scan_condition_hits(cond_seq: str) -> tuple[
    list[tuple[str, str, list[str]]],
    int,
    int,
    dict[str, str],
    dict[str, str],
    list[str],
    list[dict],
]:
    """식별 조회. 한 식이 실패해도 나머지는 계속한다.

    반환: (ordered hits, raw, unique, strategy_tags, primary_cond, seqs, seq_stats)
    """
    try:
        from api.condition_catalog import parse_cond_seq_list

        seqs = parse_cond_seq_list(cond_seq)
    except Exception:
        text = str(cond_seq or "").strip()
        if not text:
            raise ValueError("조건식 번호가 비었습니다.")
        seqs = [text]
    tags: dict[str, str] = {}
    primary: dict[str, str] = {}
    seq_stats: list[dict] = []
    by_code: dict[str, tuple[str, list[str]]] = {}
    order: list[str] = []
    raw_n = 0
    for seq in seqs:
        try:
            rows = fetch_condition_stocks(seq)
        except Exception as exc:
            seq_stats.append(
                {
                    "seq": seq,
                    "name": _seq_name(seq),
                    "status": "FAIL",
                    "count": 0,
                    "error": str(exc)[:80],
                }
            )
            print(f"[pick] 조건식 {seq} 조회 실패 — 나머지 계속: {exc}", flush=True)
            continue
        count = len(rows)
        raw_n += count
        seq_stats.append(
            {
                "seq": seq,
                "name": _seq_name(seq),
                "status": "OK" if count else "EMPTY",
                "count": count,
                "error": "",
            }
        )
        for code, name in rows:
            if code not in by_code:
                by_code[code] = (name, [seq])
                order.append(code)
                continue
            prev_name, hit_seqs = by_code[code]
            if seq not in hit_seqs:
                hit_seqs.append(seq)
            if name and not prev_name:
                by_code[code] = (name, hit_seqs)
    hits = [(code, by_code[code][0], list(by_code[code][1])) for code in order]
    unique_n = len(hits)
    ordered = list(hits)
    try:
        from trading.condition_strategy import pick_primary_cond_seq

        decorated = []
        for idx, (code, name, seq_list) in enumerate(hits):
            prim, strategy, rank = pick_primary_cond_seq(list(seq_list))
            tags[code] = strategy
            primary[code] = prim
            decorated.append((int(rank), idx, code, name, seq_list))
        decorated.sort(key=lambda row: (row[0], row[1]))
        ordered = [(code, name, seq_list) for _rank, _idx, code, name, seq_list in decorated]
    except Exception:
        ordered = list(hits)
    return ordered, raw_n, unique_n, tags, primary, seqs, seq_stats


def _select_fair_candidates(
    hits: list[tuple[str, str, list[str]]],
    *,
    seqs: list[str],
    max_scan: int,
    quota: int,
) -> tuple[list[tuple[str, str, list[str]]], int]:
    """상한 초과 시 다중 포착 우선 + 검색식별 최소 쿼터 + 잔여 우선순위 채움."""
    max_scan = max(1, int(max_scan))
    quota = max(0, int(quota))
    if len(hits) <= max_scan:
        return list(hits), 0
    selected: list[tuple[str, str, list[str]]] = []
    seen: set[str] = set()

    def _add(row: tuple[str, str, list[str]]) -> bool:
        if len(selected) >= max_scan or row[0] in seen:
            return False
        seen.add(row[0])
        selected.append(row)
        return True

    multi = [row for row in hits if len(row[2]) >= 2]
    multi.sort(key=lambda row: (-len(row[2]), hits.index(row)))
    for row in multi:
        if len(selected) >= max_scan:
            break
        _add(row)

    by_seq: dict[str, list[tuple[str, str, list[str]]]] = {seq: [] for seq in seqs}
    for row in hits:
        for seq in row[2]:
            if seq in by_seq:
                by_seq[seq].append(row)
    taken = {seq: 0 for seq in seqs}
    progressed = True
    while progressed and len(selected) < max_scan:
        progressed = False
        for seq in seqs:
            if taken[seq] >= quota or len(selected) >= max_scan:
                continue
            for row in by_seq.get(seq, []):
                if row[0] in seen:
                    continue
                if _add(row):
                    taken[seq] += 1
                    progressed = True
                    break

    for row in hits:
        if len(selected) >= max_scan:
            break
        _add(row)
    return selected, max(0, len(hits) - len(selected))


def format_seq_scan_summary(result, *, title: str, when: str = "") -> list[str]:
    """검색식별 포착 현황 블록. 이모지 없음."""
    seqs = list(getattr(result, "seqs", None) or [])
    stats = list(getattr(result, "seq_stats", None) or [])
    span = f"{seqs[0]}~{seqs[-1]}" if len(seqs) >= 2 else (seqs[0] if seqs else "")
    stamp = f" ({when})" if when else ""
    lines = [
        "====================",
        f"[{title}] 조건검색식 {span} 전수 조회{stamp}".rstrip(),
        "====================",
        f"[1] 검색식별 포착 현황 (총 {len(stats) or len(seqs)}개)",
    ]
    ok_n = empty_n = fail_n = 0
    for row in stats:
        seq = row.get("seq", "")
        name = row.get("name") or seq
        status = str(row.get("status") or "")
        count = int(row.get("count") or 0)
        if status == "FAIL":
            fail_n += 1
            err = str(row.get("error") or "실패")
            lines.append(f"* {seq}({name}): FAIL ({err})")
        elif status == "EMPTY":
            empty_n += 1
            lines.append(f"* {seq}({name}): EMPTY 0건")
        else:
            ok_n += 1
            lines.append(f"* {seq}({name}): OK {count}건")
    unique_n = int(getattr(result, "unique_n", 0) or getattr(result, "cond_hits_unique", 0) or 0)
    multi_n = int(getattr(result, "multi_hit_n", 0) or 0)
    analyzed = int(getattr(result, "analyzed_n", 0) or 0)
    dropped = int(getattr(result, "dropped_by_cap", 0) or 0)
    cap_note = f" (상한 초과 제외 {dropped}건)" if dropped else ""
    lines.append(
        f"- 중복 제거 후 고유 종목: {unique_n}건 / 다중 포착(2식+): {multi_n}건 / 분석 대상: {analyzed}건{cap_note}"
    )
    responded = ok_n + empty_n
    lines.append(
        f"> 요약: {len(stats)}개 검색식 중 {responded}개 응답"
        f"(성공 {ok_n}, 빈결과 {empty_n}, 실패 {fail_n}), 고유 {unique_n}건 분석 대상 {analyzed}건."
    )
    lines.append("====================")
    return lines


def hit_tag(seq_list: list[str] | None) -> str:
    seqs = [str(s) for s in (seq_list or []) if str(s)]
    return f"[{'+'.join(seqs)}]" if seqs else ""


def _append_pick_history_jsonl(result: PickResult, *, path: Path | None = None, cfg: dict | None = None) -> None:
    cfg = cfg or _nextday_cfg()
    if not bool(cfg.get("pick_history_log_enabled", True)):
        return
    target = path or _HISTORY_PATH
    try:
        top_n = result.effective_top_n if result.effective_top_n is not None else len(result.ranked)
        picks = []
        for rank, (data, score) in enumerate(result.ranked[: max(0, int(top_n))], 1):
            code = _norm_code(data.stk_cd)
            picks.append(
                {
                    "code": data.stk_cd,
                    "name": data.stk_nm,
                    "rank": rank,
                    "total": score.total,
                    "rank_score": _compute_rank_score(
                        score,
                        cfg,
                        event_penalty=float(cfg.get("stock_event_warn_penalty", 0) or 0)
                        if result.stock_event_flags.get(code)
                        else 0.0,
                        hit_count=len(result.hit_seqs.get(data.stk_cd, []) or []) or 1,
                        us_meta=result.us_sector_by_code.get(code),
                    ),
                    "us_sector": dict(result.us_sector_by_code.get(code) or {}),
                    "leader_pts": _leader_pts(score),
                    "strategy_key": result.strategy_tags.get(data.stk_cd, ""),
                    "primary_cond_seq": result.primary_cond.get(data.stk_cd, ""),
                    "stock_events": list(result.stock_event_flags.get(code, [])),
                }
            )
        row = {
            "run_at": result.run_at.isoformat(timespec="seconds"),
            "mode": "nextday",
            "cond_seq": result.cond_seq,
            "cond_hits_raw": result.cond_hits_raw,
            "cond_hits_unique": result.cond_hits_unique,
            "ok_min_score": result.ok_min_score,
            "effective_top_n": result.effective_top_n,
            "regime_note": result.regime_note,
            "picks": picks,
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False)
        with _HISTORY_LOCK:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception as exc:
        print(f"[pick] 추천 스냅샷 기록 실패: {exc}", flush=True)


def _evaluate_regime(markets) -> tuple[str, bool]:
    """Bear/Panic 이면 (안내문구, True). markets 비어 있으면 fail-open."""
    if not markets:
        return "", False
    bear = False
    for m in markets.values():
        if getattr(m, "risky", False) or getattr(m, "panic", False):
            bear = True
            break
        state = getattr(m, "state", "")
        if callable(state):
            try:
                state = state()
            except Exception:
                state = ""
        if str(state) in ("Bear", "Panic"):
            bear = True
            break
    if bear:
        return "약세/패닉 국면: 추천 기준 +10점 상향 및 추천 수 상한 제한", True
    return "", False


def effective_ok_min_score(cfg: dict | None = None, *, bear: bool = False) -> int:
    cfg = cfg or _pick_filter_cfg()
    bonus = int(cfg.get("bear_regime_score_bonus", 10)) if bear else 0
    return POSITIVE_MIN + bonus


def effective_top_n(
    top_n: int,
    cfg: dict | None = None,
    *,
    event_warnings: list[str] | None = None,
    bear: bool = False,
) -> int:
    cfg = cfg or _pick_filter_cfg()
    n = max(0, int(top_n))
    warnings = event_warnings or []
    high_impact = any(w.startswith("[HIGH]") for w in warnings)
    if high_impact and bool(cfg.get("event_calendar_enabled", True)):
        n = min(n, int(cfg.get("event_high_impact_top_n_cap", 2)))
    if bear:
        n = min(n, int(cfg.get("bear_regime_top_n_cap", 2)))
    return n


def run_pick(
    host: str,
    cond_seq: str,
    *,
    require_today: bool = False,
    progress: Callable[[str], None] | None = None,
    max_stocks: int = MAX_STOCKS,
    rank_key: Callable[[tuple[FlowData, SmartScore]], tuple] = _rank_key,
    tag: str = "pick",
    pick_mode: str = "nextday",
    top_n: int | None = None,
) -> PickResult:
    """조건검색 → 종목별 analyze → 순위. require_today 면 첫 종목에 오늘 시세가 없을 때 MarketClosedError.
    pick_mode: nextday(익일 이벤트 창) | morning(당일 이벤트)."""
    hits, raw_n, unique_n, strategy_tags, primary_cond, seqs, seq_stats = _scan_condition_hits(cond_seq)
    label_name = _label_for_seqs(cond_seq, seqs)
    rank_cfg = _nextday_cfg()
    scan_cap = max_stocks
    if max_stocks == MAX_STOCKS:
        try:
            scan_cap = max(1, int(rank_cfg.get("max_scan_stocks", MAX_STOCKS) or MAX_STOCKS))
        except (TypeError, ValueError):
            scan_cap = MAX_STOCKS
    try:
        quota = max(0, int(rank_cfg.get("per_seq_min_quota", 4) or 0))
    except (TypeError, ValueError):
        quota = 4
    selected, dropped = _select_fair_candidates(hits, seqs=seqs, max_scan=scan_cap, quota=quota)
    stocks = [(code, name) for code, name, _seq_list in selected]
    hit_seqs = {code: list(seq_list) for code, _name, seq_list in hits}
    result = PickResult(cond_seq, label_name, found=len(hits))
    result.cond_hits_raw = raw_n
    result.cond_hits_unique = unique_n
    result.strategy_tags = strategy_tags
    result.primary_cond = primary_cond
    result.seqs = list(seqs)
    result.seq_stats = list(seq_stats)
    result.unique_n = unique_n
    result.hit_seqs = hit_seqs
    result.multi_hit_n = sum(1 for _c, _n, seq_list in hits if len(seq_list) >= 2)
    result.dropped_by_cap = dropped
    result.skipped = dropped
    targets = stocks
    today = datetime.now().strftime("%Y%m%d")

    scored: list[tuple[FlowData, SmartScore]] = []
    for idx, (code, name) in enumerate(targets, 1):
        data = fetch_flow_data(host, code, name)
        if require_today and not scored and data.prices and data.prices[0][0] != today:
            raise MarketClosedError(f"최근 거래일 {data.prices[0][0]} (오늘 {today} 데이터 없음)")
        if not data.has_any:
            result.failed.append(data.label)
        else:
            scored.append((data, calculate_smart_score(data)))
        if progress and idx % 10 == 0 and idx < len(targets):
            progress(f"[{tag}] {idx}/{len(targets)} 종목 분석 완료")

    cfg = _pick_filter_cfg()
    try:
        from trading.market_analyzer import get_market_status

        result.markets = get_market_status(host) or {}
    except Exception as exc:
        print(f"[pick] 시황 조회 실패 (fail-open): {exc}", flush=True)
        result.markets = {}

    result.regime_note, bear = _evaluate_regime(result.markets)
    result.ok_min_score = effective_ok_min_score(cfg, bear=bear)
    result.pick_mode = pick_mode
    us_ctx = _prepare_us_sector(host, rank_cfg, pick_mode=pick_mode, markets=result.markets, bear=bear)
    if us_ctx is not None:
        result.us_regime = us_ctx.regime
        result.us_weight = us_ctx.weight
        result.us_sectors_ok = us_ctx.sectors_ok
        result.us_sectors_total = us_ctx.sectors_total
        result.us_sectors_fallback = us_ctx.sectors_fallback
        result.us_as_of = us_ctx.as_of
        if us_ctx.fallback_used == "MAP_MISSING":
            result.us_weight = 0.0

    if bool(cfg.get("event_calendar_enabled", True)):
        if pick_mode == "morning":
            event_dates: set[date] = {result.run_at.date()}
        else:
            event_dates = nextday_event_dates(result.run_at)
        result.event_warnings = _check_upcoming_events(event_dates)
    else:
        event_dates = set()
        result.event_warnings = []

    try:
        result.stock_event_flags = _match_stock_events(
            scored, _load_calendar_events(), dates=event_dates or None
        )
    except Exception as exc:
        print(f"[pick] 개별 이벤트 매핑 실패 (fail-open): {exc}", flush=True)
        result.stock_event_flags = {}

    try:
        penalty = max(0.0, float(rank_cfg.get("stock_event_warn_penalty", 0) or 0))
    except (TypeError, ValueError):
        penalty = 0.0

    def _keyed(item: tuple[FlowData, SmartScore]):
        if rank_key is not _rank_key:
            return rank_key(item)
        code = _norm_code(item[0].stk_cd)
        pen = penalty if result.stock_event_flags.get(code) else 0.0
        hit_n = len(result.hit_seqs.get(item[0].stk_cd, []) or result.hit_seqs.get(code, []) or []) or 1
        us_meta = None
        if us_ctx is not None:
            try:
                us_meta = _us_meta_for(code, us_ctx, rank_cfg)
                kr_score = _compute_rank_score(item[1], rank_cfg, event_penalty=pen, hit_count=hit_n)
                us_meta["kr_rank_score"] = kr_score
                us_meta["final_score"] = _compute_rank_score(
                    item[1], rank_cfg, event_penalty=pen, hit_count=hit_n, us_meta=us_meta
                )
                us_meta["name"] = item[0].stk_nm
                us_meta["code"] = code
                result.us_sector_by_code[code] = us_meta
            except Exception as exc:
                print(f"[pick] 미국 섹터 점수 실패 {code}: {exc}", flush=True)
                us_meta = None
        return _rank_key(item, cfg=rank_cfg, event_penalty=pen, hit_count=hit_n, us_meta=us_meta)

    scored = sorted(scored, key=_keyed, reverse=True)
    scored, result.excluded_liquidity = _filter_liquidity(scored, rank_cfg)
    result.ranked = scored
    result.analyzed_n = len(scored)

    held, sector_counts, sector_pct, pf = _portfolio_snapshot(host)
    sector_max, hard_pct = _sector_limits()
    result.ranked, result.excluded_held, result.excluded_sector = filter_ranked_by_portfolio(
        result.ranked,
        held_codes=held,
        held_sector_counts=sector_counts,
        held_sector_pct=sector_pct,
        exclude_held=bool(cfg.get("exclude_held_in_pick", True)),
        respect_sector_cap=bool(cfg.get("respect_sector_cap", True)),
        sector_max_count=sector_max,
        sector_hard_pct=hard_pct,
    )

    if top_n is not None:
        result.effective_top_n = effective_top_n(
            top_n, cfg, event_warnings=result.event_warnings, bear=bear
        )

    result.swap_lines = _swap_lines_for_pick(host, result.ranked, portfolio=pf)
    if pick_mode == "nextday":
        _append_pick_history_jsonl(result, cfg=rank_cfg)
    return result


def _swap_lines_for_pick(host: str, ranked: list[tuple[FlowData, SmartScore]], portfolio=None) -> list[str]:
    try:
        pf = portfolio
        if pf is None:
            from trading.portfolio_manager import try_portfolio

            pf = try_portfolio(host, refresh=False)
        if pf is None:
            return []
        holdings = holdings_from_portfolio(pf, host=host)
        buys = [BuyRow(code=d.stk_cd, name=d.stk_nm, buy_score=s.total) for d, s in ranked[:8]]
        return propose_rebalance_swaps(holdings, buys).lines
    except Exception as exc:
        print(f"[pick] 교체 후보 산출 실패: {exc}", flush=True)
        return []


def candidate_block(
    rank: int,
    data: FlowData,
    score: SmartScore,
    *,
    strategy_key: str = "",
    stock_events: list[str] | None = None,
    rank_score: float | None = None,
    leader_bonus: float | None = None,
    hit_label: str = "",
    continuity_tag: str = "",
    multi_bonus: float | None = None,
) -> str:
    """후보 1종목 (HTML). Design Language: [N] / * / - / >.
    종목 요약(총점·주포 위치) → [점수 구성] 계산식 + 영역별 소계·항목 전부(항목 → 점수) → 체크 포인트."""
    tag = f" [{esc(strategy_key)}]" if strategy_key else ""
    hit = f" {esc(hit_label)}" if hit_label else ""
    cont = f" [{esc(continuity_tag)}]" if continuity_tag else ""
    lines = [
        f"[{rank}위] {bold(data.label)}{hit}{tag}{cont}",
        f"* {level_icon(score.total)} {bold(f'{score.total}점 · {score.conclusion}')}",
    ]
    if rank_score is not None:
        bonus_txt = f" (주포 가점 {leader_bonus:+.1f})" if leader_bonus else ""
        multi_txt = f" (다중가점 {multi_bonus:+.1f} 포함)" if multi_bonus else ""
        lines.append(f"* 순위점수 {rank_score:.1f}점{bonus_txt}{multi_txt}")
    events = stock_events or []
    if events:
        lines.append(f"* 주의: 개별 HIGH 이벤트 ({esc(events[0])})")
    else:
        lines.append("* 주의: 개별 HIGH 이벤트 없음")
    leader = score.leader
    if leader is None:
        section = next((s for s in score.sections if s.key == "leader"), None)
        lines.append(f"* 주포: {esc(section.summary if section else '주포 없음')}")
    else:
        span = f"{leader.days}일" if leader.adjusted else "60일"
        avg = f" · 평단 {bold(f'{leader.avg_price:,.0f}원')}" if leader.avg_price else " · 평단가 산출 불가"
        lines.append(f"* 주포: {bold(esc(leader.name))} ({span} {leader.net_amt / 100:+,.1f}억){avg}")
        if score.leader_distance:
            lines.append(f" - 현재 위치: {under(score.leader_distance)}")
    lines += score_breakdown_lines(score)
    watch = support_watch(score)
    if watch:
        lines.append(esc(f"> 체크: {watch}"))
    return "\n".join(lines)


def _filter_header_lines(result: PickResult, *, title: str, effective_n: int) -> list[str]:
    regime = result.regime_note or "정상 국면"
    event_count = len(result.event_warnings)
    lines = [
        "====================",
        bold(f"[1] {title} ({condition_label(result.cond_seq, result.cond_name)} / 상위 {effective_n}종목)"),
        f"* 시황/이벤트: {esc(regime)} / 이벤트 주의 {event_count}건",
    ]
    for warn in result.event_warnings[:8]:
        lines.append(f"  - {esc(warn)}")
    lines.append(
        f"* 스캔: 원본 {result.cond_hits_raw or result.found}건 -> 중복 제거 {result.cond_hits_unique or result.found}건"
    )
    lines.append(
        f"* 사전 제외: 보유중 {len(result.excluded_held)}종목 / 섹터한도 초과 {len(result.excluded_sector)}종목"
        f" / 유동성미달 {len(result.excluded_liquidity)}건"
    )
    lines.append("> 참고: 보유 종목 및 섹터 한도 초과 종목은 추천 슬롯에서 제외됨")
    lines.append("====================")
    return lines


def pick_blocks(result: PickResult, top_n: int) -> list[str]:
    """텔레그램 HTML 블록 목록 (이모지 없음)."""
    cfg = _pick_filter_cfg()
    _, bear = _evaluate_regime(result.markets)
    effective_n = result.effective_top_n
    if effective_n is None:
        effective_n = effective_top_n(top_n, cfg, event_warnings=result.event_warnings, bear=bear)

    scan = format_seq_scan_summary(result, title="장후추천", when=f"{result.run_at:%H:%M}")
    head = scan + _filter_header_lines(result, title="장후 익일 추천", effective_n=effective_n)
    head.append(italic(f"{result.run_at:%m/%d %H:%M}"))
    if str(result.cond_seq).strip() == "0":
        head.append(
            esc(
                '확인: 기존 config/data/settings.json에 "cond_seq": "0"이 저장되어 있으면 '
                '"0,1,2,3,4,5"로 갱신해야 즉시 반영된다'
            )
        )
    if not result.found:
        return ["\n".join(head + ["조건검색 결과 종목이 없습니다."])]
    support = sum(1 for _, s in result.ranked if s.points("leader") > 0)
    head.append(
        esc(
            f"조건검색 {result.found}종목 → 분석 {len(result.ranked)}"
            + (f" · 실패 {len(result.failed)}" if result.failed else "")
            + (f" · 초과 제외 {result.skipped}" if result.skipped else "")
        )
        + f" · 주포 지지선 가점 {bold(f'{support}종목')}"
    )
    head.append(italic("순위: 주포 지지선 가점 종목 우선 → 종합 점수순"))
    if not result.ranked:
        return ["\n".join(head + ["분석 가능한 종목이 없습니다."])]

    top = result.ranked[:effective_n]
    gap_report = format_gap_filter_report(
        total=len(top),
        immediate_n=len(top),
        deferred=[],
        swaps=result.swap_lines or None,
    )
    blocks = ["\n".join(head), esc(gap_report)]
    rank_cfg = _nextday_cfg()
    blocks += [
        candidate_block(
            rank,
            data,
            score,
            strategy_key=result.strategy_tags.get(data.stk_cd, ""),
            stock_events=result.stock_event_flags.get(_norm_code(data.stk_cd), []),
            rank_score=_compute_rank_score(
                score,
                rank_cfg,
                event_penalty=float(rank_cfg.get("stock_event_warn_penalty", 0) or 0)
                if result.stock_event_flags.get(_norm_code(data.stk_cd))
                else 0.0,
                hit_count=len(result.hit_seqs.get(data.stk_cd, []) or []) or 1,
                us_meta=result.us_sector_by_code.get(_norm_code(data.stk_cd)),
            ),
            leader_bonus=min(
                _leader_pts(score) * float(rank_cfg.get("leader_bonus_per_pt", 1.0) or 0),
                float(rank_cfg.get("leader_bonus_cap", 8.0) or 0),
            ),
            hit_label=hit_tag(result.hit_seqs.get(data.stk_cd, [])),
            multi_bonus=_multi_cond_bonus(len(result.hit_seqs.get(data.stk_cd, []) or []) or 1, rank_cfg),
        )
        for rank, (data, score) in enumerate(top, 1)
    ]
    others = result.ranked[effective_n : effective_n + _OTHERS_SHOWN]
    tail: list[str] = []
    if others:
        tail.append(bold("그 외 순위"))
        tail += [
            f"{level_icon(score.total)} {rank}. {esc(data.label)} {bold(f'{score.total}점')}"
            f" · 주포 {score.points('leader'):+d}"
            for rank, (data, score) in enumerate(others, effective_n + 1)
        ]
    if result.failed:
        tail.append(f"[ERR] 조회 실패: {esc(', '.join(result.failed))}")
    tail.append(italic("상세: analyze {종목} · 매수 판단은 직접 확인 후 진행"))
    blocks.append("\n".join(tail))
    us_block = _us_sector_report_block(result, top)
    if us_block:
        blocks.append(us_block)
    return blocks


def _us_sector_report_block(result: PickResult, top: list[tuple[FlowData, SmartScore]]) -> str:
    if not result.us_sector_by_code and not result.us_as_of:
        return ""
    from overseas.sector_map import format_us_sector_report

    rows = []
    for data, _score in top:
        meta = dict(result.us_sector_by_code.get(_norm_code(data.stk_cd)) or {})
        if not meta:
            continue
        meta.setdefault("name", data.stk_nm)
        meta.setdefault("code", _norm_code(data.stk_cd))
        rows.append(meta)
    return format_us_sector_report(
        rows,
        pick_mode=result.pick_mode or "nextday",
        weight=result.us_weight,
        sectors_ok=result.us_sectors_ok,
        sectors_total=result.us_sectors_total,
        sectors_fallback=result.us_sectors_fallback,
        as_of=result.us_as_of or result.run_at.strftime("%Y-%m-%d %H:%M"),
    )
