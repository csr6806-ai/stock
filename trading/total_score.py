"""종합 점수 가중 통합 — 절대값 가산(+시황·+섹터) 폐기, 100점 기준 비율 합산 (최종 점수 상·하한 없음).

문제(스케일 불일치):
  예전: (차트×0.3 + 수급×0.7) + 시황(±30) + 섹터(+15/−10)
  → 본점수가 약한 종목이 섹터 +10만으로 매수 컷을 넘김.

해결(Weighted Integration) — 각 항목 0~100, 가중치 높은 순:
  최종 = 수급×55% + 차트×25% + [섹터×5% + 시황×5% + 유동성×5% + 재료·일정×5%]
  [ ] 4개 = '환경·재료 종합'(합 20%) — 리포트는 한 점수로 묶어 보여 주고 상세는 펼치기.
  시황 Market Score(-30~+30) · 섹터 score_adj/kind → 0~100 로 정규화 후 비율만 곱함.
  유동성 = 거래대금·체결 품질 (trading/liquidity_score.py)
  재료·일정 = D-Day 기대감·재료 소멸·뉴스 트래픽 폭증 (event_driven_analyzer.calculate_event_score)
  산출하지 못한 항목(유동성·재료 미분석)은 중립 50점 — 가중치 합 1.0 유지.
  가중치는 trading/weight_config.WeightConfigManager 가 settings.json(total_score.weights)에서 읽어 검증하고,
  텔레그램 setweight 로 재시작 없이 바꾼다 — calculate_total_score 는 호출마다 최신 값을 가져온다.

Threshold Guard (본점수 < 65):
  차트·수급만으로 만든 core 가 65 미만이면 섹터 가중치를 절반(5%→2.5%)으로 Cap 하고,
  남은 비중은 차트·수급 비율로 재배분. 테마 과적합으로 매수 컷(BUY_CUTOFF)을 뚫지 못하게 방어.
  같은 구간에서 양(+) extras(뉴스 호재 등)는 extras_cap_when_weak_core(기본 +10)로 상한.
  음수 악재 감점은 전액 반영.

차트-수급 괴리 가드:
  min(chart, supply) < divergence_min_component(기본 35)이면 총점 상한을 적용한다.
  25~35 구간은 divergence_soft_band 로 62에서 연속 완화하고, 25 이하는 62 고정.
  우세축이 divergence_strong_pillar_min 이상이면 테이퍼 구간에만 보너스를 더한다.
  cap 0 이면 비활성. Panic 상한과 동시이면 더 낮은(보수적) 값을 적용.

비중 밖 보정 (가중합 뒤에 더함 — 약한 core 호재 캡 · 괴리/Panic 상한):
  extras : AI 뉴스(−30~+30, 재료 소멸이면 호재분 0) + 추매 판정
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from trading import market_analyzer
from trading.weight_config import (
    AUX_KEYS,
    DEFAULT_WEIGHT_BOUNDS,
    DEFAULT_WEIGHTS,
    WEIGHT_LABELS,
    WEIGHT_TOL,
    current_weights,
    current_weights_for_regime,
    normalize_regime_key,
    weight_manager,
)
from trading.weight_config import WeightValidationError, validate_weights  # noqa: F401 — 기존 import 경로 유지

# 가중치는 import 시점에 고정하지 않는다 — 계산할 때마다 WeightConfigManager 에서 최신 값을 읽는다 (Hot-Reload).
assert math.isclose(sum(DEFAULT_WEIGHTS.values()), 1.0, abs_tol=WEIGHT_TOL)
_LIVE_ALIASES = {
    "W_SUPPLY": "supply",
    "W_CHART": "chart",
    "W_SECTOR": "sector",
    "W_MARKET": "market",
    "W_LIQUIDITY": "liquidity",
    "W_EVENT": "event",
    "SD_WEIGHT": "supply",
    "CHART_WEIGHT": "chart",
}


def __getattr__(name: str):
    """하위 호환: total_score.W_SUPPLY 등 속성 접근은 항상 현재 가중치 (from-import 는 그 순간 값이라 쓰지 말 것)."""
    if name in _LIVE_ALIASES:
        return current_weights()[_LIVE_ALIASES[name]]
    if name == "WEIGHTS":
        return current_weights()
    raise AttributeError(f"module 'trading.total_score' has no attribute {name!r}")


CORE_GUARD = 65  # 본점수 미만이면 섹터 가중 절반
BUY_CUTOFF = 60  # 매수 컷오프 (문서·가드 설명용 · 실제 기준은 settings auto_buy/watchlist min_score)
SECTOR_GUARD_FACTOR = 0.5
NEUTRAL_100 = 50  # 산출하지 못한 항목(유동성·재료 미분석 등)의 중립 점수

# 시황·섹터 → 0~100 정규화 (시황 폭 = market_analyzer.SCORE_LIMIT, 호출 시점 값)
_SECTOR_POS_SPAN = 15.0  # Mega +15
_SECTOR_NEG_SPAN = 10.0  # Fake −10

# kind 고정 맵 (adj 없을 때 직관적 표기)
_SECTOR_KIND_100: dict[str, int] = {
    "mega": 95,
    "normal": 75,
    "fake": 15,
}


def _fmt_pct(w: float) -> str:
    pct = w * 100
    return f"{pct:.0f}%" if abs(pct - round(pct)) < 0.05 else f"{pct:.1f}%"


def weights_text(sep: str = "+", *, spaced: bool = False) -> str:
    """'수급55%+차트25%+섹터5%+시황5%+유동성5%+재료5%' (현재 가중치, 높은 순 · 같으면 정의 순)."""
    w = current_weights()
    order = sorted(w, key=lambda k: -w[k])
    gap = " " if spaced else ""
    return f"{gap}{sep}{gap}".join(f"{WEIGHT_LABELS[k]}{gap}{_fmt_pct(w[k])}" for k in order)


def aux_weights_text() -> str:
    """'섹터·시황·유동성·재료 20%'."""
    w = current_weights()
    return f"{'·'.join(WEIGHT_LABELS[k] for k in AUX_KEYS)} {_fmt_pct(sum(w[k] for k in AUX_KEYS))}"


@dataclass
class TotalScoreBreakdown:
    chart_100: int
    supply_100: int
    sector_100: int
    market_100: int
    core_100: float
    w_chart: float
    w_supply: float
    w_sector: float
    w_market: float
    guard_applied: bool
    weighted: float
    extras: int = 0
    extras_note: str = ""
    panic: bool = False
    total: int = 0
    reasons: list[str] = field(default_factory=list)
    liquidity_100: int = NEUTRAL_100
    w_liquidity: float = 0.0
    event_100: int = NEUTRAL_100
    w_event: float = 0.0
    base_weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))  # 이 계산에 쓴 설정 가중치 (Guard 전)
    extras_capped: int = 0  # 호재 상한으로 깎인 점수 (0=미적용)
    divergence_guarded: bool = False
    regime_profile: str = "default"
    weight_source: str = ""
    missing_redistributed: bool = False
    redistributed_keys: tuple[str, ...] = ()
    sanitized_keys: tuple[str, ...] = ()
    shadow_regime_key: str = ""
    shadow_regime_total: float | None = None
    shadow_delta: float | None = None
    regime_blend_alpha: float | None = None

    @property
    def shadow_summary(self) -> str:
        if self.shadow_delta is None or abs(self.shadow_delta) < 2.0:
            return ""
        return (
            f"국면 비교(가상): {self.shadow_regime_key or 'default'} 적용 시 "
            f"{self.shadow_regime_total:.1f}점 (차이 {self.shadow_delta:+.1f}점)"
        )

    # -- 환경·재료 종합 (섹터·시황·유동성·재료) -------------------------------

    @property
    def aux_parts(self) -> list[tuple[str, int, float]]:
        """[(라벨, 0~100 점수, 적용 가중치)] — Guard 로 섹터 가중치가 줄었으면 줄어든 값."""
        return [
            ("섹터", self.sector_100, self.w_sector),
            ("시황", self.market_100, self.w_market),
            ("유동성", self.liquidity_100, self.w_liquidity),
            ("재료", self.event_100, self.w_event),
        ]

    @property
    def aux_weight(self) -> float:
        return sum(w for _, _, w in self.aux_parts)

    @property
    def aux_points(self) -> float:
        """총점에 기여한 점수 (4개 항목 점수×가중치 합)."""
        return sum(v * w for _, v, w in self.aux_parts)

    @property
    def aux_100(self) -> int:
        """4개 항목을 적용 가중치로 평균한 0~100 묶음 점수."""
        return round(self.aux_points / self.aux_weight) if self.aux_weight else NEUTRAL_100

    @property
    def formula(self) -> str:
        """텔레그램용 한 줄 (가중치 높은 순): '수급55×55% + 차트60×25% + 환경63×20% = … → 68'."""
        parts = [
            f"수급{self.supply_100}×{self.w_supply:.0%}",
            f"차트{self.chart_100}×{self.w_chart:.0%}",
            f"환경·재료{self.aux_100}×{self.aux_weight:.1%}",
        ]
        body = " + ".join(parts) + f" = {self.weighted:.1f}"
        if self.guard_applied:
            body += f" · Guard(본점{self.core_100:.0f}<{CORE_GUARD}→섹터½)"
        if self.extras_capped:
            body += f" · 호재캡(−{self.extras_capped})"
        if self.extras:
            body += f" {self.extras_note or f'extras{self.extras:+d}'}"
        body += f" → 종합 {self.total}"
        if self.divergence_guarded:
            body += " (괴리상한)"
        if self.panic and self.total == _panic_cap():
            body += f" (Panic상한 {_panic_cap()})"
        return body

    @property
    def weight_line(self) -> str:
        return (
            f"가중 수급{self.w_supply:.0%}/차트{self.w_chart:.0%}/섹터{self.w_sector:.1%}/"
            f"시황{self.w_market:.0%}/유동성{self.w_liquidity:.0%}/재료{self.w_event:.0%}"
        )

    @property
    def profile_summary(self) -> str:
        source = self.weight_source or "기본값"
        if self.missing_redistributed and self.redistributed_keys:
            labels = ",".join(WEIGHT_LABELS.get(k, k) for k in self.redistributed_keys)
            redist = labels
        else:
            redist = "없음"
        return f"프로필={self.regime_profile}({source}) / 재배분={redist}"


def _panic_cap() -> int:
    return market_analyzer.PANIC_TOTAL_CAP


def market_to_100(market_score: int | float) -> int:
    """Market Score(-SCORE_LIMIT~+SCORE_LIMIT, 기본 ±30) → 0~100. 중립(0) = 50."""
    span = float(market_analyzer.SCORE_LIMIT)
    return int(max(0, min(100, round(50.0 + float(market_score) / span * 50.0))))


def sector_to_100(score_adj: int | float = 0, kind: str = "") -> int:
    """섹터 보정(adj/kind) → 0~100. 중립 = 50 · Mega≈95 · Fake≈15."""
    key = (kind or "").strip().lower()
    if key == "leader":
        # Leader 0~+5 → 50~75
        return int(max(0, min(100, round(50.0 + float(score_adj) * 5.0))))
    if key in _SECTOR_KIND_100:
        return _SECTOR_KIND_100[key]
    adj = float(score_adj)
    if adj >= 0:
        return int(max(0, min(100, round(50.0 + adj / _SECTOR_POS_SPAN * 50.0))))
    return int(max(0, min(100, round(50.0 + adj / _SECTOR_NEG_SPAN * 50.0))))


def _cfg_float(cfg: dict, key: str, default: float) -> float | None:
    if key not in cfg or cfg.get(key) is None:
        return float(default)
    try:
        return float(cfg.get(key))
    except (TypeError, ValueError):
        return None


def _divergence_cap_limit(chart_100: float, supply_100: float, cfg: dict) -> float | None:
    """차트·수급 저점수에 대한 총점 상한. 해당 없으면 None."""
    cfg = cfg or {}
    base_min_raw = _cfg_float(cfg, "divergence_min_component", 35.0)
    base_min = 35.0 if base_min_raw is None else base_min_raw
    base_cap_raw = _cfg_float(cfg, "divergence_total_cap", 62.0)
    if base_cap_raw is None:
        base_cap = 62.0
    else:
        base_cap = base_cap_raw
    if base_cap <= 0:
        return None

    soft_raw = _cfg_float(cfg, "divergence_soft_band", 10.0)
    # 누락은 기본 10, 잘못됐거나 음수면 레거시 절벽(0)
    if "divergence_soft_band" in cfg and soft_raw is None:
        soft_band = 0.0
    elif soft_raw is None:
        soft_band = 10.0
    else:
        soft_band = max(0.0, soft_raw)

    bonus_raw = _cfg_float(cfg, "divergence_strong_pillar_bonus", 6.0)
    bonus_cfg = 6.0 if bonus_raw is None else max(0.0, bonus_raw)
    pillar_raw = _cfg_float(cfg, "divergence_strong_pillar_min", 85.0)
    pillar_min = 85.0 if pillar_raw is None else pillar_raw

    low = min(float(chart_100), float(supply_100))
    high = max(float(chart_100), float(supply_100))
    if low >= base_min:
        return None

    bonus = bonus_cfg if high >= pillar_min else 0.0
    floor = base_min - soft_band
    if soft_band <= 0.0 or low <= floor:
        return float(base_cap)

    t = (low - floor) / soft_band
    cap = base_cap + (t * (10.0 + bonus))
    return min(100.0, cap)


def format_divergence_taper_summary(cfg: dict | None = None) -> str:
    """종합점수 괴리 가드 연속 테이퍼 요약 (이모지 없음)."""
    from trading.report_format import SEP

    cfg = cfg or {}
    pullback = _divergence_cap_limit(32.0, 92.0, cfg or {
        "divergence_min_component": 35.0,
        "divergence_total_cap": 62.0,
        "divergence_soft_band": 10.0,
        "divergence_strong_pillar_bonus": 6.0,
        "divergence_strong_pillar_min": 85.0,
    })
    weak = _divergence_cap_limit(20.0, 40.0, {
        "divergence_min_component": 35.0,
        "divergence_total_cap": 62.0,
        "divergence_soft_band": 10.0,
    })
    pullback_txt = f"{pullback:.1f}" if pullback is not None else "없음"
    weak_txt = f"{weak:.1f}" if weak is not None else "없음"
    return "\n".join(
        [
            SEP,
            "[1] 종합점수 괴리 가드 연속 테이퍼 요약",
            "* 적용 구간: 저점수 25.0 ~ 35.0 (25.0 미만은 기존 62.0 상한 유지)",
            f"- 눌림목 예시: 수급 92 / 차트 32 -> 상한 62.0 -> {pullback_txt} (우세축 85+ 보정 포함)",
            f"- 부실 괴리: 수급 40 / 차트 20 -> 상한 {weak_txt} 엄격 유지",
            "> 요약: 1점 차이 절벽 탈락 해소 및 가중치 합계 1.0 불변성 유지",
            SEP,
        ]
    )


def stock_core_score(
    chart_100: int | float, supply_100: int | float, weights: dict[str, float] | None = None
) -> float:
    """차트·수급만 재정규화한 본점수. Guard 판정용. 두 가중치가 모두 0 이면 단순 평균."""
    w = weights or current_weights()
    denom = w["chart"] + w["supply"]
    if denom <= 0:
        return (float(chart_100) + float(supply_100)) / 2
    return float(chart_100) * (w["chart"] / denom) + float(supply_100) * (w["supply"] / denom)


def _finite_number(value) -> float | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _to_100(value: int | float | None) -> int:
    """0~100 척도로 정의된 보조 항목(섹터·시황·유동성·재료) 환산값 — 범위 밖은 자른다."""
    if value is None:
        return NEUTRAL_100
    num = _finite_number(value)
    if num is None:
        return NEUTRAL_100
    return int(max(0, min(100, round(num))))


def _score(value: int | float) -> int:
    """차트·수급 점수 — 상·하한 없이 그대로 (100 초과·0 미만이면 가중합에도 그만큼 반영)."""
    num = _finite_number(value)
    if num is None:
        return NEUTRAL_100
    return int(round(num))


def _water_fill_missing(base: dict[str, float], missing_keys: list[str], bounds: dict) -> dict[str, float] | None:
    """결측 가중치를 남은 항목에 나누되 상한을 넘기지 않는다. 남으면 None."""
    work = dict(base)
    pool = 0.0
    for key in missing_keys:
        pool += float(work.get(key) or 0.0)
        work[key] = 0.0
    valid = [k for k in DEFAULT_WEIGHTS if k not in missing_keys]

    def _hi(key: str) -> float:
        pair = bounds.get(key) if isinstance(bounds, dict) else None
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            return float(pair[1])
        return 1.0

    for _ in range(6):
        if pool <= 1e-9:
            break
        open_keys = [k for k in valid if work[k] < _hi(k) - WEIGHT_TOL]
        if not open_keys:
            break
        weight_sum = sum(max(work[k], 0.0) for k in open_keys)
        distributed = 0.0
        for key in open_keys:
            share = pool * ((max(work[key], 0.0) / weight_sum) if weight_sum else (1.0 / len(open_keys)))
            add = min(share, max(0.0, _hi(key) - work[key]))
            work[key] += add
            distributed += add
        if distributed <= 1e-12:
            break
        pool -= distributed
    if pool > 1e-6 or not math.isclose(sum(work.values()), 1.0, abs_tol=1e-6):
        return None
    return work


def calculate_total_score(
    chart: int | float,
    supply: int | float,
    *,
    market_score: int | float = 0,
    sector_adj: int | float = 0,
    sector_kind: str = "",
    sector_100: int | float | None = None,
    market_100: int | float | None = None,
    liquidity: int | float | None = None,
    event_catalyst: int | float | None = None,
    extras: int = 0,
    extras_note: str = "",
    panic: bool = False,
    regime_label: str = "",
    use_regime_weights: bool | None = None,
    _skip_shadow: bool = False,
) -> TotalScoreBreakdown:
    """100점 기준 가중 통합 + Threshold Guard · 약한 core 호재 캡 · 차트/수급 괴리 가드.

    방어 동작:
      1) 시황·섹터는 절대점이 아니라 0~100 환산 후 비율만 반영 → 테마가 본점 60을 70으로 들어올리지 못함.
      2) core(차트·수급) < 65 이면 섹터 가중 절반, 잔여 비중은 차트·수급에 재배분.
      3) core < 65 이고 extras > extras_cap_when_weak_core 이면 양(+) 호재만 캡 (악재는 전액).
      4) min(chart, supply) < divergence_min_component 이면 연속 테이퍼 상한 (0=비활성).
         25 이하는 divergence_total_cap 고정. Panic 상한과 동시이면 더 낮은 상한 적용.
      차트·수급 점수는 자르지 않고 그대로 가중합. 섹터·시황·유동성·재료는 0~100 환산.
      5) liquidity·event_catalyst 가 None(미산출)이면 중립 50점 — 가중치 합 1.0 유지.
    가중치는 호출할 때마다 WeightConfigManager 에서 읽는다 (setweight 변경이 재시작 없이 다음 계산부터 반영).
    """
    from utils.settings import get_total_score_settings

    cfg = get_total_score_settings()
    extras_cap = int(cfg.get("extras_cap_when_weak_core", 10))
    div_min = float(cfg.get("divergence_min_component", 35))
    try:
        core_guard = float(cfg.get("core_guard", CORE_GUARD))
    except (TypeError, ValueError):
        core_guard = float(CORE_GUARD)
    try:
        sector_factor = float(cfg.get("sector_guard_factor", SECTOR_GUARD_FACTOR))
    except (TypeError, ValueError):
        sector_factor = float(SECTOR_GUARD_FACTOR)

    mkt100 = _to_100(market_100) if market_100 is not None else market_to_100(market_score)
    manager = weight_manager()
    if use_regime_weights is None:
        regime_on = manager.regime_weights_enabled()
    else:
        regime_on = bool(use_regime_weights)
    blend_alpha = None
    if regime_on:
        if not panic and not str(regime_label or "").strip():
            base, regime_profile, blend_alpha = manager.get_blended_for_regime(
                "", market_100=mkt100, panic=False
            )
            weight_source = manager.source
        else:
            key = normalize_regime_key(regime_label, market_100=mkt100, panic=panic)
            base, regime_profile, weight_source = manager.get_for_regime(key, force=True)
    else:
        base, regime_profile, weight_source = current_weights(), "default", manager.source
    assert math.isclose(sum(base.values()), 1.0, abs_tol=WEIGHT_TOL), base
    sanitized: list[str] = []

    def _take_score(name: str, raw) -> int:
        if raw is None or _finite_number(raw) is None:
            if raw is not None:
                sanitized.append(name)
            return NEUTRAL_100
        return _score(raw)

    def _take_100(name: str, raw, *, missing_neutral: bool) -> int:
        if raw is None:
            return NEUTRAL_100 if missing_neutral else _to_100(raw)
        if _finite_number(raw) is None:
            sanitized.append(name)
            return NEUTRAL_100
        return _to_100(raw)

    c100, s100 = _take_score("chart", chart), _take_score("supply", supply)
    if sector_100 is not None:
        sec100 = _take_100("sector", sector_100, missing_neutral=True)
    else:
        sec100 = sector_to_100(sector_adj, sector_kind)
    if market_100 is not None:
        mkt100 = _take_100("market", market_100, missing_neutral=True)
    liq100 = _take_100("liquidity", liquidity, missing_neutral=True)
    evt100 = _take_100("event", event_catalyst, missing_neutral=True)

    missing_keys = [
        key
        for key, raw in (("liquidity", liquidity), ("event", event_catalyst))
        if raw is None or _finite_number(raw) is None
    ]
    missing_redistributed = False
    redistributed_keys: tuple[str, ...] = ()
    work = dict(base)
    if manager.missing_factor_redistribute() and missing_keys:
        bounds = manager._active_bounds_locked() or DEFAULT_WEIGHT_BOUNDS
        filled = _water_fill_missing(work, missing_keys, bounds)
        if filled is not None:
            work = filled
            missing_redistributed = True
            redistributed_keys = tuple(missing_keys)
        else:
            work = dict(base)

    core = stock_core_score(c100, s100, work)
    wc, ws, wsec, wm, wl, we = (work[k] for k in ("chart", "supply", "sector", "market", "liquidity", "event"))
    base_for_guard = work
    denom = work["chart"] + work["supply"]
    guard = core < core_guard and wsec > 0 and denom > 0
    reasons: list[str] = []
    if missing_redistributed:
        labels = ",".join(WEIGHT_LABELS.get(k, k) for k in redistributed_keys)
        reasons.append(f"결측 팩터 재배분({labels})")
    if sanitized:
        reasons.append("비유한값 중립화(" + ",".join(sanitized) + ")")

    if guard:
        # 섹터 과적합 Cap: 가중치 절반 → 약한 본점수가 테마만으로 BUY_CUTOFF 돌파 방지
        freed = wsec * (1.0 - sector_factor)
        wsec *= sector_factor
        wc += freed * (base_for_guard["chart"] / denom)
        ws += freed * (base_for_guard["supply"] / denom)
        reasons.append(f"Threshold Guard: 본점 {core:.0f}<{core_guard:g} → 섹터 가중 ×{sector_factor:g}")

    raw_extras = int(extras)
    used_extras = raw_extras
    extras_cut = 0
    if core < core_guard and raw_extras > extras_cap:
        used_extras = extras_cap
        extras_cut = raw_extras - extras_cap
        reasons.append(
            f"호재 상한: extras {raw_extras:+d}→{extras_cap:+d} (본점 {core:.0f}<{core_guard:g}, 최대 +{extras_cap})"
        )

    weighted = c100 * wc + s100 * ws + sec100 * wsec + mkt100 * wm + liq100 * wl + evt100 * we
    total = round(weighted + used_extras)
    if not math.isfinite(float(total)):
        total = 0
        reasons.append("비유한 총점 차단")

    divergence_guarded = False
    limits: list[float] = []
    div_limit = _divergence_cap_limit(float(c100), float(s100), cfg)
    if div_limit is not None:
        divergence_guarded = True
        limits.append(float(div_limit))
        reasons.append(
            f"극단 괴리 가드: 차트 {c100} / 수급 {s100} (min<{div_min:g}) → 총점 상한 {div_limit:.1f}"
        )
    if panic:
        limits.append(float(_panic_cap()))
    if limits:
        lim = min(limits)
        if total > lim:
            if panic and lim == float(_panic_cap()):
                reasons.append(f"Panic 상한 {_panic_cap()}점")
            # 정수 총점이 소수 상한을 넘지 않게 내림
            total = int(math.floor(lim + 1e-9))

    note = extras_note
    if used_extras and not note:
        note = f"{used_extras:+d}"
    if extras_cut:
        cap_bit = f"호재캡 {raw_extras:+d}→{used_extras:+d}"
        note = f"{note} · {cap_bit}".strip(" ·") if note else cap_bit

    breakdown = TotalScoreBreakdown(
        chart_100=c100,
        supply_100=s100,
        sector_100=sec100,
        market_100=mkt100,
        core_100=core,
        w_chart=wc,
        w_supply=ws,
        w_sector=wsec,
        w_market=wm,
        guard_applied=guard,
        weighted=weighted,
        extras=used_extras,
        extras_note=note,
        panic=panic,
        total=total,
        reasons=reasons,
        liquidity_100=liq100,
        w_liquidity=wl,
        event_100=evt100,
        w_event=we,
        base_weights=base,
        extras_capped=extras_cut,
        divergence_guarded=divergence_guarded,
        regime_profile=regime_profile,
        weight_source=weight_source,
        missing_redistributed=missing_redistributed,
        redistributed_keys=redistributed_keys,
        sanitized_keys=tuple(sanitized),
        regime_blend_alpha=blend_alpha,
    )
    if not _skip_shadow and bool(cfg.get("regime_shadow_enabled", True)):
        try:
            shadow = calculate_total_score(
                chart,
                supply,
                market_score=market_score,
                sector_adj=sector_adj,
                sector_kind=sector_kind,
                sector_100=sector_100,
                market_100=market_100,
                liquidity=liquidity,
                event_catalyst=event_catalyst,
                extras=extras,
                extras_note=extras_note,
                panic=panic,
                regime_label=regime_label,
                use_regime_weights=not regime_on,
                _skip_shadow=True,
            )
            breakdown.shadow_regime_key = shadow.regime_profile
            breakdown.shadow_regime_total = float(shadow.total)
            breakdown.shadow_delta = round(float(shadow.total) - float(total), 2)
            if breakdown.regime_blend_alpha is None:
                breakdown.regime_blend_alpha = shadow.regime_blend_alpha
        except Exception:
            breakdown.shadow_regime_total = None
            breakdown.shadow_delta = None
    return breakdown
