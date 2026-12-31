"""미국 세분화 섹터 매핑과 대표 티커 등락률.

국내 ka* TR 은 쓰지 않는다. 시세는 overseas.quotes 와 QQQ/SPY 프록시만 사용한다.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

_ROOT = Path(__file__).resolve().parent.parent
_CORR_RANK = {"상": 3, "중": 2, "하": 1}
_PROXY_TICKERS = (("ND", "QQQ"), ("NY", "SPY"))
_MAPPING_CACHE: dict[str, tuple[tuple[int, int], dict[str, "SectorMatch"], dict[str, list["SectorMatch"]]]] = {}

QuoteFn = Callable[[str, str, str], Any]
DailyFn = Callable[..., Any]


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _split_csv(raw: Any) -> list[str]:
    text = str(raw or "").replace("·", ",")
    out: list[str] = []
    for part in text.split(","):
        item = part.strip().upper()
        if item and item not in out:
            out.append(item)
    return out


def _kr_codes(raw: Any) -> list[str]:
    codes: list[str] = []
    for part in str(raw or "").replace(" ", "").split(","):
        digits = "".join(ch for ch in part if ch.isdigit())
        if not digits:
            continue
        code = digits.zfill(6)
        if code not in codes:
            codes.append(code)
    return codes


def raw_sector_score(avg_return_pct: float, return_scale: float = 10.0) -> float:
    return _clamp(50.0 + float(avg_return_pct) * float(return_scale), 0.0, 100.0)


def effective_us_score(raw_score: float, corr_strength: str, corr_mult: dict | None = None) -> float:
    table = corr_mult or {"상": 1.0, "중": 0.8, "하": 0.5}
    try:
        mult = float(table.get(str(corr_strength or "").strip(), 1.0))
    except (TypeError, ValueError):
        mult = 1.0
    return 50.0 + (float(raw_score) - 50.0) * mult


def resolve_weight(cfg: dict, *, pick_mode: str, regime: str, regime_known: bool = True) -> float:
    if not bool(cfg.get("us_sector_enabled", True)):
        return 0.0
    key = "us_sector_weight_morning" if pick_mode == "morning" else "us_sector_weight_pick"
    by_regime = cfg.get("us_sector_weight_by_regime") or {}
    weight = None
    # 퀀트 랩에서 모드 가중치를 승인하면 국면 표보다 그 값을 우선한다.
    if bool(cfg.get("us_sector_weight_use_mode")) and key in cfg:
        weight = cfg.get(key)
    elif regime_known and isinstance(by_regime, dict) and regime in by_regime:
        weight = by_regime.get(regime)
    if weight is None:
        weight = cfg.get(key, 0.55 if pick_mode == "morning" else 0.50)
    try:
        value = float(weight)
    except (TypeError, ValueError):
        value = 0.55 if pick_mode == "morning" else 0.50
    return _clamp(value, 0.50, 0.80)


def blend_rank_score(kr_rank_score: float, us_score: float, weight: float, *, headwind_penalty: float = 0.0) -> float:
    w = _clamp(float(weight), 0.0, 1.0)
    return float(us_score) * w + float(kr_rank_score) * (1.0 - w) - max(0.0, float(headwind_penalty))


@dataclass
class SectorMatch:
    sector_code: str
    sub_sector: str
    us_etfs: list[str]
    us_tickers: list[str]
    corr_strength: str
    kr_codes: list[str]
    gics_major: str = ""


@dataclass
class SectorQuote:
    sector_code: str
    return_pct: float | None = None
    ok: bool = False
    fetched_at: float = 0.0
    source: str = ""


@dataclass
class UsSectorContext:
    enabled: bool = True
    map_ok: bool = False
    fallback_used: str = ""
    regime: str = "SIDEWAYS"
    pick_mode: str = "nextday"
    weight: float = 0.0
    as_of: str = ""
    sectors_ok: int = 0
    sectors_total: int = 0
    sectors_fallback: int = 0
    matches_by_kr: dict[str, list[SectorMatch]] = field(default_factory=dict)
    quotes: dict[str, SectorQuote] = field(default_factory=dict)
    proxy_return_pct: float | None = None
    lead_returns: dict[str, float] = field(default_factory=dict)
    cfg: dict = field(default_factory=dict)


def load_sector_mapping(path: str | Path | None = None) -> tuple[dict[str, SectorMatch], dict[str, list[SectorMatch]]]:
    """연동 사용=Y 행만 읽어 sector_code / 6자리 종목코드 인덱스를 만든다."""
    import openpyxl

    target = Path(path) if path else _ROOT / "config" / "data" / "us_kr_sector_mapping.xlsx"
    if not target.is_absolute():
        target = _ROOT / target
    stamp: tuple[int, int] | None = None
    try:
        st = target.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    cached = _MAPPING_CACHE.get(str(target))
    if stamp is not None and cached is not None and cached[0] == stamp:
        by_sector, by_kr = cached[1], cached[2]
        return dict(by_sector), {code: list(rows) for code, rows in by_kr.items()}
    wb = openpyxl.load_workbook(target, read_only=True, data_only=True)
    try:
        ws = wb["US_KR_Sector_Mapping"]
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    header_idx = None
    headers: list[str] = []
    for idx, row in enumerate(rows):
        values = [str(cell or "").strip() for cell in row]
        if "섹터코드" in values and "한국 종목코드" in values:
            header_idx = idx
            headers = values
            break
    if header_idx is None:
        raise ValueError("US_KR_Sector_Mapping 헤더 없음")
    col = {name: headers.index(name) for name in headers if name}
    by_sector: dict[str, SectorMatch] = {}
    by_kr: dict[str, list[SectorMatch]] = {}
    for row in rows[header_idx + 1 :]:
        if not row:
            continue
        use = str(row[col["연동 사용"]] or "").strip().upper()
        if use != "Y":
            continue
        sector_code = str(row[col["섹터코드"]] or "").strip()
        if not sector_code:
            continue
        match = SectorMatch(
            sector_code=sector_code,
            sub_sector=str(row[col["세분화 섹터"]] or "").strip(),
            us_etfs=_split_csv(row[col["미국 대표 ETF"]]),
            us_tickers=_split_csv(row[col["미국 대표 종목(티커)"]]),
            corr_strength=str(row[col["연관성"]] or "").strip(),
            kr_codes=_kr_codes(row[col["한국 종목코드"]]),
            gics_major=str(row[col["GICS 대분류"]] or "").strip() if "GICS 대분류" in col else "",
        )
        by_sector[sector_code] = match
        for code in match.kr_codes:
            by_kr.setdefault(code, []).append(match)
    if stamp is not None:
        _MAPPING_CACHE[str(target)] = (stamp, by_sector, by_kr)
    return by_sector, by_kr


def _cache_path(cfg: dict) -> Path:
    raw = str(cfg.get("us_sector_cache_path") or "config/data/us_sector_cache.json")
    path = Path(raw)
    return path if path.is_absolute() else _ROOT / path


def _load_cache(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_cache(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _daily_change_pct(host: str, stex: str, code: str, daily_fn: DailyFn) -> float | None:
    frame = daily_fn(host, stex, code, days=15)
    if frame is None or getattr(frame, "empty", True) or len(frame) < 2:
        return None
    close = frame["close"].astype(float)
    prev = float(close.iloc[-2])
    last = float(close.iloc[-1])
    if not prev:
        return None
    return (last / prev - 1.0) * 100.0


def fetch_ticker_return(
    host: str,
    code: str,
    *,
    quote_fn: QuoteFn | None = None,
    daily_fn: DailyFn | None = None,
    stex_hint: str = "",
) -> tuple[float | None, str]:
    """현재가 등락률을 우선하고, 없으면 일봉 전일 대비를 쓴다."""
    if quote_fn is None or daily_fn is None:
        from overseas.quotes import fetch_quote, load_daily_frame

        quote_fn = quote_fn or fetch_quote
        daily_fn = daily_fn or load_daily_frame
    order = [stex_hint] if stex_hint else []
    for stex in ("ND", "NY", "NA"):
        if stex not in order:
            order.append(stex)
    last_err = ""
    for stex in order:
        if not stex:
            continue
        try:
            quote = quote_fn(host, stex, code)
        except Exception as exc:
            last_err = str(exc)
            continue
        change = getattr(quote, "change_pct", None)
        ok = bool(getattr(quote, "ok", False))
        if ok and change is not None:
            return float(change), stex
        try:
            daily = _daily_change_pct(host, stex, code, daily_fn)
        except Exception as exc:
            last_err = str(exc)
            daily = None
        if daily is not None:
            return float(daily), stex
        last_err = str(getattr(quote, "error", "") or last_err)
    return None, last_err


def _usable_cache(entry: dict, *, now: float, ttl: float, max_stale_hours: float) -> bool:
    if not isinstance(entry, dict) or entry.get("return_pct") is None:
        return False
    try:
        fetched = float(entry.get("fetched_at") or 0)
    except (TypeError, ValueError):
        return False
    age = now - fetched
    return 0 <= age <= ttl and age <= max_stale_hours * 3600


def _stale_but_allowed(entry: dict, *, now: float, max_stale_hours: float) -> bool:
    if not isinstance(entry, dict) or entry.get("return_pct") is None:
        return False
    try:
        fetched = float(entry.get("fetched_at") or 0)
    except (TypeError, ValueError):
        return False
    age = now - fetched
    return 0 <= age <= max_stale_hours * 3600


def _sector_return(
    host: str,
    match: SectorMatch,
    *,
    cache: dict,
    now: float,
    ttl: float,
    max_stale_hours: float,
    quote_fn: QuoteFn | None,
    daily_fn: DailyFn | None,
    sleep_fn: Callable[[float], None] | None,
) -> SectorQuote:
    symbols = list(match.us_etfs) or list(match.us_tickers)
    values: list[float] = []
    source = "etf" if match.us_etfs else "ticker"
    ticker_cache = cache.setdefault("tickers", {})
    for symbol in symbols:
        cached = ticker_cache.get(symbol) if isinstance(ticker_cache.get(symbol), dict) else {}
        if _usable_cache(cached, now=now, ttl=ttl, max_stale_hours=max_stale_hours):
            values.append(float(cached["return_pct"]))
            continue
        if sleep_fn and values:
            sleep_fn(0.3)
        ret, stex = fetch_ticker_return(
            host,
            symbol,
            quote_fn=quote_fn,
            daily_fn=daily_fn,
            stex_hint=str(cached.get("stex") or ""),
        )
        if ret is None and _stale_but_allowed(cached, now=now, max_stale_hours=max_stale_hours):
            values.append(float(cached["return_pct"]))
            continue
        if ret is None:
            continue
        ticker_cache[symbol] = {"return_pct": ret, "stex": stex, "fetched_at": now}
        values.append(ret)
    if not values and match.us_etfs and match.us_tickers:
        source = "ticker"
        for symbol in match.us_tickers:
            cached = ticker_cache.get(symbol) if isinstance(ticker_cache.get(symbol), dict) else {}
            if _usable_cache(cached, now=now, ttl=ttl, max_stale_hours=max_stale_hours):
                values.append(float(cached["return_pct"]))
                continue
            ret, stex = fetch_ticker_return(
                host, symbol, quote_fn=quote_fn, daily_fn=daily_fn, stex_hint=str(cached.get("stex") or "")
            )
            if ret is None:
                continue
            ticker_cache[symbol] = {"return_pct": ret, "stex": stex, "fetched_at": now}
            values.append(ret)
    if not values:
        return SectorQuote(match.sector_code, ok=False, fetched_at=now, source=source)
    return SectorQuote(
        match.sector_code,
        return_pct=sum(values) / len(values),
        ok=True,
        fetched_at=now,
        source=source,
    )


def _proxy_return(
    host: str,
    *,
    cache: dict,
    now: float,
    ttl: float,
    max_stale_hours: float,
    quote_fn: QuoteFn | None,
    daily_fn: DailyFn | None,
) -> float | None:
    values: list[float] = []
    ticker_cache = cache.setdefault("tickers", {})
    for stex, symbol in _PROXY_TICKERS:
        cached = ticker_cache.get(symbol) if isinstance(ticker_cache.get(symbol), dict) else {}
        if _usable_cache(cached, now=now, ttl=ttl, max_stale_hours=max_stale_hours):
            values.append(float(cached["return_pct"]))
            continue
        ret, found = fetch_ticker_return(
            host, symbol, quote_fn=quote_fn, daily_fn=daily_fn, stex_hint=stex
        )
        if ret is None and _stale_but_allowed(cached, now=now, max_stale_hours=max_stale_hours):
            values.append(float(cached["return_pct"]))
            continue
        if ret is None:
            continue
        ticker_cache[symbol] = {"return_pct": ret, "stex": found or stex, "fetched_at": now}
        values.append(ret)
    if not values:
        try:
            from overseas.market import get_us_market_status

            regimes = get_us_market_status(host)
            for status in regimes.values():
                change = getattr(status, "change_pct", None)
                if change is not None and getattr(status, "close", 0):
                    values.append(float(change))
        except Exception:
            return None
    if not values:
        return None
    return sum(values) / len(values)


def build_context(
    host: str,
    cfg: dict,
    *,
    pick_mode: str = "nextday",
    regime: str = "SIDEWAYS",
    quote_fn: QuoteFn | None = None,
    daily_fn: DailyFn | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    now: float | None = None,
    regime_known: bool = True,
) -> UsSectorContext:
    ctx = UsSectorContext(
        enabled=bool(cfg.get("us_sector_enabled", True)),
        regime=regime or "SIDEWAYS",
        pick_mode=pick_mode,
        cfg=cfg,
        as_of=datetime.now().strftime("%Y-%m-%d %H:%M"),
    )
    if not ctx.enabled:
        ctx.fallback_used = "DISABLED"
        ctx.weight = 0.0
        return ctx
    ctx.weight = resolve_weight(cfg, pick_mode=pick_mode, regime=ctx.regime, regime_known=regime_known)
    map_path = cfg.get("us_sector_map_path") or "config/data/us_kr_sector_mapping.xlsx"
    try:
        by_sector, by_kr = load_sector_mapping(map_path)
    except Exception as exc:
        print(f"[us-sector] 매핑 파일 없음 또는 읽기 실패: {exc}", flush=True)
        ctx.fallback_used = "MAP_MISSING"
        ctx.weight = 0.0
        ctx.map_ok = False
        return ctx
    ctx.map_ok = True
    ctx.matches_by_kr = by_kr
    ctx.sectors_total = len(by_sector)
    ttl = float(cfg.get("us_sector_cache_ttl_sec", 1800) or 1800)
    stale_h = float(cfg.get("us_sector_max_stale_hours", 12) or 12)
    stamp = time.time() if now is None else now
    cache_file = _cache_path(cfg)
    cache = _load_cache(cache_file)
    for match in by_sector.values():
        quote = _sector_return(
            host,
            match,
            cache=cache,
            now=stamp,
            ttl=ttl,
            max_stale_hours=stale_h,
            quote_fn=quote_fn,
            daily_fn=daily_fn,
            sleep_fn=sleep_fn,
        )
        ctx.quotes[match.sector_code] = quote
        if quote.ok:
            ctx.sectors_ok += 1
        else:
            ctx.sectors_fallback += 1
    if bool(cfg.get("us_lead_blend_enabled", True)):
        ticker_cache = cache.setdefault("tickers", {})
        for match in by_sector.values():
            if not match.us_tickers:
                continue
            symbol = match.us_tickers[0]
            cached = ticker_cache.get(symbol) if isinstance(ticker_cache.get(symbol), dict) else {}
            if _usable_cache(cached, now=stamp, ttl=ttl, max_stale_hours=stale_h):
                ctx.lead_returns[match.sector_code] = float(cached["return_pct"])
                continue
            ret, stex = fetch_ticker_return(
                host,
                symbol,
                quote_fn=quote_fn,
                daily_fn=daily_fn,
                stex_hint=str(cached.get("stex") or ""),
            )
            if ret is None and _stale_but_allowed(cached, now=stamp, max_stale_hours=stale_h):
                ctx.lead_returns[match.sector_code] = float(cached["return_pct"])
                continue
            if ret is None:
                continue
            ticker_cache[symbol] = {"return_pct": ret, "stex": stex, "fetched_at": stamp}
            ctx.lead_returns[match.sector_code] = float(ret)
    ctx.proxy_return_pct = _proxy_return(
        host,
        cache=cache,
        now=stamp,
        ttl=ttl,
        max_stale_hours=stale_h,
        quote_fn=quote_fn,
        daily_fn=daily_fn,
    )
    _save_cache(cache_file, cache)
    return ctx


def score_stock(code: str, ctx: UsSectorContext) -> dict:
    """한 종목의 US 섹터 점수와 폴백 정보를 만든다."""
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    kr = digits.zfill(6) if digits else ""
    scale = float(ctx.cfg.get("us_sector_return_scale", 10.0) or 10.0)
    corr_mult = ctx.cfg.get("us_sector_corr_mult") or {"상": 1.0, "중": 0.8, "하": 0.5}
    base = {
        "sector_code": "",
        "sub_sector": "",
        "us_return_pct": None,
        "effective_us_score": 50.0,
        "corr_strength": "",
        "corr_mult": 1.0,
        "w_us": 0.0 if not ctx.map_ok or not ctx.enabled else ctx.weight,
        "fallback_used": ctx.fallback_used or "",
        "headwind": False,
        "lead_return_pct": None,
        "sector_return_pct": None,
        "align_bonus": 0.0,
    }
    if not ctx.enabled or not ctx.map_ok:
        base["fallback_used"] = ctx.fallback_used or "MAP_MISSING"
        base["w_us"] = 0.0
        return base
    matches = list(ctx.matches_by_kr.get(kr) or [])
    if not matches:
        base["fallback_used"] = "UNMAPPED"
        if ctx.proxy_return_pct is None:
            base["w_us"] = 0.0
            base["effective_us_score"] = 50.0
            return base
        raw = raw_sector_score(ctx.proxy_return_pct, scale)
        base.update(
            {
                "us_return_pct": ctx.proxy_return_pct,
                "effective_us_score": effective_us_score(raw, "상", corr_mult),
                "corr_strength": "상",
                "corr_mult": float(corr_mult.get("상", 1.0)),
                "fallback_used": "UNMAPPED",
            }
        )
        return base
    match = sorted(matches, key=lambda item: _CORR_RANK.get(item.corr_strength, 0), reverse=True)[0]
    quote = ctx.quotes.get(match.sector_code)
    fallback = ""
    ret = quote.return_pct if quote and quote.ok else None
    if ret is None:
        if match.corr_strength == "하" or ctx.proxy_return_pct is None:
            base.update(
                {
                    "sector_code": match.sector_code,
                    "sub_sector": match.sub_sector,
                    "corr_strength": match.corr_strength,
                    "fallback_used": "PROXY_QQQ_SPY" if match.corr_strength != "하" else "DOMESTIC",
                    "w_us": 0.0,
                    "effective_us_score": 50.0,
                }
            )
            return base
        ret = ctx.proxy_return_pct
        fallback = "PROXY_QQQ_SPY"
    sector_ret = ret
    lead = ctx.lead_returns.get(match.sector_code)
    if lead is not None and bool(ctx.cfg.get("us_lead_blend_enabled", True)):
        try:
            weight = float(ctx.cfg.get("us_lead_blend_weight", 0.30))
        except (TypeError, ValueError):
            weight = 0.30
        weight = _clamp(weight, 0.0, 0.5)
        ret = (1.0 - weight) * float(sector_ret) + weight * float(lead)
    raw = raw_sector_score(ret, scale)
    try:
        mult = float(corr_mult.get(match.corr_strength, 1.0))
    except (TypeError, ValueError):
        mult = 1.0
    base.update(
        {
            "sector_code": match.sector_code,
            "sub_sector": match.sub_sector,
            "us_return_pct": ret,
            "sector_return_pct": sector_ret,
            "lead_return_pct": lead,
            "effective_us_score": effective_us_score(raw, match.corr_strength, corr_mult),
            "corr_strength": match.corr_strength,
            "corr_mult": mult,
            "fallback_used": fallback,
        }
    )
    return base


def align_bonus_pts(meta: dict | None, cfg: dict | None = None) -> float:
    """섹터와 대표 종목이 같이 오를 때만 최종 추천 점수에 더한다."""
    meta = meta or {}
    cfg = cfg or {}
    try:
        pts = max(0.0, float(cfg.get("us_align_bonus_pts", 2.0)))
    except (TypeError, ValueError):
        pts = 2.0
    sector = meta.get("sector_return_pct")
    lead = meta.get("lead_return_pct")
    if sector is None or lead is None:
        return 0.0
    try:
        if float(sector) > 0 and float(lead) > 0:
            return pts
    except (TypeError, ValueError):
        return 0.0
    return 0.0


def apply_headwind(meta: dict, cfg: dict, regime: str) -> dict:
    mins = cfg.get("us_sector_min_score") or {}
    pens = cfg.get("us_sector_headwind_penalty") or {}
    try:
        floor = float(mins.get(regime, 50.0))
    except (TypeError, ValueError):
        floor = 50.0
    try:
        penalty = float(pens.get(regime, 0.0))
    except (TypeError, ValueError):
        penalty = 0.0
    out = dict(meta)
    if float(out.get("w_us") or 0) > 0 and float(out.get("effective_us_score") or 50) < floor:
        out["headwind"] = True
        out["headwind_penalty"] = penalty
        out["reason"] = "US_SECTOR_HEADWIND"
    else:
        out["headwind"] = False
        out["headwind_penalty"] = 0.0
    return out


def format_us_sector_report(
    rows: list[dict],
    *,
    pick_mode: str,
    weight: float,
    sectors_ok: int,
    sectors_total: int,
    sectors_fallback: int,
    as_of: str,
) -> str:
    mode = "오전 매수 후보" if pick_mode == "morning" else "내일의 매수 후보"
    us_pct = int(round(float(weight) * 100))
    kr_pct = 100 - us_pct
    lines = [
        "====================",
        "[1] 미국 세분화 섹터 가중 반영 요약",
        f"* 적용 모드: {mode} (US {us_pct}% / 국내 {kr_pct}%)",
        f"* 미국 섹터 데이터: 정상 {sectors_ok}/{sectors_total} / 폴백 {sectors_fallback} (기준시각 {as_of})",
    ]
    for idx, row in enumerate(rows, 1):
        ret = row.get("us_return_pct")
        ret_txt = "없음" if ret is None else f"{float(ret):+.2f}%"
        fallback = row.get("fallback_used") or "없음"
        if fallback == "":
            fallback = "없음"
        sector = row.get("sub_sector") or "미매핑"
        code = row.get("sector_code") or "-"
        lines.append(
            f"- [{idx}위] {row.get('name') or ''} ({row.get('code') or ''}) | 섹터: {sector} ({code})"
        )
        lines.append(
            f"  - US 등락률: {ret_txt} / US 점수: {float(row.get('effective_us_score') or 50):.1f}"
            f" (연관성 {row.get('corr_strength') or '-'}, 배수 {float(row.get('corr_mult') or 0):.1f})"
        )
        lines.append(
            f"  - 국내 점수: {float(row.get('kr_rank_score') or 0):.1f} / 최종 점수: {float(row.get('final_score') or 0):.1f}"
            f" (폴백: {fallback})"
        )
        bonus = float(row.get("align_bonus") or 0.0)
        if bonus > 0:
            lines.append(f"  - 동조 가점: +{bonus:.1f}")
        else:
            lines.append("  - 동조 가점: 없음")
    if rows and rows[0].get("headwind"):
        lines.append("> 판단: 미국 섹터 역풍, 순위 감점")
    elif rows:
        lines.append("> 판단: 미국 주도 섹터 강세 동조, 진입 후보 유지")
    else:
        lines.append("> 판단: 미국 섹터 반영 대상 없음")
    lines.append("====================")
    return "\n".join(lines)


def heatmap_snapshot(*, map_path: str | None = None, cache_path: str | None = None) -> dict:
    """캐시에 있는 미국 섹터 등락만 모아 대시보드용 가벼운 행을 만든다. 시세 API는 호출하지 않는다."""
    cfg = {
        "us_sector_map_path": map_path or "config/data/us_kr_sector_mapping.xlsx",
        "us_sector_cache_path": cache_path or "config/data/us_sector_cache.json",
    }
    by_sector, _by_kr = load_sector_mapping(cfg["us_sector_map_path"])
    cache = _load_cache(_cache_path(cfg))
    ticker_cache = cache.get("tickers") if isinstance(cache.get("tickers"), dict) else {}
    now = time.time()
    rows: list[dict] = []
    for match in by_sector.values():
        symbols = list(match.us_etfs) or list(match.us_tickers)
        values: list[float] = []
        fallback = ""
        for symbol in symbols:
            cached = ticker_cache.get(symbol) if isinstance(ticker_cache.get(symbol), dict) else {}
            if cached.get("return_pct") is None:
                continue
            try:
                values.append(float(cached["return_pct"]))
            except (TypeError, ValueError):
                continue
        if not values and match.us_etfs and match.us_tickers:
            fallback = "TICKER"
            for symbol in match.us_tickers:
                cached = ticker_cache.get(symbol) if isinstance(ticker_cache.get(symbol), dict) else {}
                if cached.get("return_pct") is None:
                    continue
                try:
                    values.append(float(cached["return_pct"]))
                except (TypeError, ValueError):
                    continue
        ret = (sum(values) / len(values)) if values else None
        if ret is None:
            fallback = fallback or "CACHE_MISS"
        raw = raw_sector_score(ret, 10.0) if ret is not None else 50.0
        rows.append(
            {
                "sector_code": match.sector_code,
                "gics_major": match.gics_major,
                "sub_sector": match.sub_sector,
                "us_return_pct": None if ret is None else round(float(ret), 4),
                "effective_us_score": round(effective_us_score(raw, match.corr_strength), 2),
                "corr_strength": match.corr_strength,
                "kr_codes": list(match.kr_codes),
                "us_etfs": list(match.us_etfs),
                "fallback_used": fallback,
                "updated_at": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    rows.sort(key=lambda item: str(item.get("sector_code") or ""))
    return {
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(rows),
        "sectors": rows,
        "data_warning": "" if rows else "미국 섹터 매핑 없음",
    }
