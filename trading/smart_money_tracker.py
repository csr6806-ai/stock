"""주도 수급 주체(주포) 식별, 60일 추정 평균단가, 개인 20일 매물대.

주포 = 최근 60거래일 누적 순매수 금액이 가장 큰 주체(외국인 또는 진성 기관) → 추정 평단가 = 지지선.
둘 다 순매도면 가장 많이 순매도한 주체 = 주도 매도 주체(하방 주포) → 순매도일 VWAP = 1차 저항선.

수급 순도(Purity) — 금융투자(차익거래·LP) 노이즈 차단:
  외국인 = 외국인 + 기타외국인
  진성 기관 = 기관계 − 금융투자 × FIN_NOISE_HAIRCUT(0.5)   ← 그날 |금융투자| ≥ |기관계| × FIN_NOISE_SHARE(50%) 일 때만
  (금액·수량 모두 같은 식. 하루라도 보정되면 주체 이름을 '기관(진성)' 으로 표기)
평단가 — 순매수일 VWAP:
  순매수일만 골라 Σ(그날 VWAP × 그날 순매수 수량) ÷ Σ 순매수 수량, 그날 VWAP = 거래대금 ÷ 거래량.
  60일 종가 최저~최고 범위를 벗어나면 최근 20일 순매수일 VWAP → 그래도 벗어나면 예전 방식
  (순매수 금액 ÷ 순수량, 종가 범위 ±10% 안일 때만). 하방 주포 저항선은 순매도일 VWAP.
다중 기간(20일 모멘텀):
  60일 매수 주포의 최근 20일 순매수가 마이너스이고 그 순매도가 60일 누적의 TRANSITION_SHARE(30%) 이상이면
  '주포 이탈·교체 진행 중'(transition) — 채점(smart_score)에서 지지선 가산점을 제한한다.

· 금일 잠정치는 포함하되, 그 주체의 잠정 금액이나 수량이 0이면 집계 전으로 보고 금일을 뺀다.
· 신규 상장·거래정지로 60일이 안 되면 가용 일수(최소 MIN_DAYS)로 보정해 계산한다.
· 개인은 ka10059 수량을 받지 않으므로 일별 순매수 금액 ÷ 그날 종가로 수량을 추정한다.
· 모든 단가 계산은 분모(수량)가 0 이하이면 None 을 돌려준다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from trading.kiwoom_tr_manager import InvestorDay

LOOKBACK_DAYS = 60
MOMENTUM_DAYS = 20
MIN_DAYS = 10
_PRICE_RANGE_TOLERANCE = 0.10
FIN_NOISE_SHARE = 0.5  # 그날 |금융투자| 가 |기관계| 의 이 비율 이상이면 노이즈로 보고 감쇄
FIN_NOISE_HAIRCUT = 0.5  # 감쇄율 — 진성 기관 = 기관계 − 금융투자 × 0.5
TRANSITION_SHARE = 0.3  # 20일 순매도 ≥ 60일 누적 순매수 × 이 비율 → 주포 이탈·교체 진행 중

ENTITIES: tuple[tuple[str, str], ...] = (("foreign", "외국인"), ("institution", "기관"))
PURE_INSTITUTION_NAME = "기관(진성)"

METHOD_NET = "순매수 금액÷수량"
METHOD_BUY_DAYS = "순매수일 가중평균"
METHOD_SELL_DAYS = "순매도일 가중평균"
METHOD_VWAP = "순매수일 VWAP"
METHOD_VWAP_20 = "최근 20일 순매수일 VWAP"
METHOD_SELL_VWAP = "순매도일 VWAP"
VWAP_METHODS = (METHOD_VWAP, METHOD_VWAP_20)
METHOD_RETAIL_NET = "순매수 금액÷추정 수량(종가 환산)"
METHOD_RETAIL_BUY_DAYS = "순매수일 가중평균(종가 환산)"

SIDE_BUY = "buy"
SIDE_SELL = "sell"
RETAIL_DAYS = 20


@dataclass(frozen=True)
class MainEntity:
    key: str  # InvestorDay 속성명: foreign / institution
    name: str
    days: int  # 계산에 쓴 거래일 수
    start_dt: str
    end_dt: str
    net_amt: int  # 누적 순매수 금액(백만원), 하방 주포는 음수
    net_qty: int  # 누적 순매수 수량(주)
    avg_price: float | None  # 원 — 매수 주포는 평단가(지지선), 하방 주포는 순매도일 평균단가(저항선)
    method: str
    includes_provisional: bool
    other_name: str
    other_amt: int  # 다른 주체의 같은 기간 누적 순매수 금액(백만원)
    side: str = SIDE_BUY
    purified_days: int = 0  # 금융투자 노이즈를 감쇄한 날 수 (기관만)
    recent_days: int = 0  # 20일 모멘텀 계산 일수
    recent_net_amt: int = 0  # 최근 20일 누적 순매수 금액(백만원)
    decay_avg_price: float | None = None
    transition_ratio: float = 0.0
    transition_severity: str = "none"
    dual_buy: bool = False
    dual_buy_ratio: float = 0.0
    handoff: bool = False
    handoff_to: str = ""
    fin_noise_avg_haircut: float = 0.0

    @property
    def adjusted(self) -> bool:
        return self.days < LOOKBACK_DAYS

    @property
    def is_seller(self) -> bool:
        return self.side == SIDE_SELL

    @property
    def resistance(self) -> float | None:
        """1차 핵심 저항선 — 하방 주포의 순매도일 VWAP."""
        return self.avg_price if self.is_seller else None

    @property
    def transition(self) -> bool:
        """60일 매수 주포인데 최근 20일 강한 순매도 — 이탈 확정과 같다."""
        if self.transition_severity:
            return self.transition_severity == "confirmed"
        return (
            not self.is_seller
            and self.recent_net_amt < 0
            and self.net_amt > 0
            and -self.recent_net_amt >= self.net_amt * TRANSITION_SHARE
        )

    @property
    def vwap(self) -> bool:
        return self.method in VWAP_METHODS


# ---------------------------------------------------------------------------
# 수급 순도 — 진성 기관 (금융투자 노이즈 감쇄)
# ---------------------------------------------------------------------------


_CFG_DEFAULTS = {
    "smooth_fin_noise": True,
    "fin_noise_start_ratio": 0.25,
    "fin_noise_full_ratio": 0.75,
    "fin_noise_max_haircut": 0.65,
    "decay_half_life_days": 20,
    "transition_watch_ratio": 0.18,
    "transition_confirm_ratio": 0.30,
    "dual_buy_min_ratio": 0.35,
    "handoff_min_ratio": 0.30,
    "use_vwap_for_retail": True,
    "score_adjust_enabled": False,
    "dual_buy_bonus_pts": 2.0,
    "handoff_relief_pts": 1.0,
}


def _as_float(raw, default: float) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    return val if math.isfinite(val) else default


def _load_cfg() -> dict:
    cfg = dict(_CFG_DEFAULTS)
    try:
        from utils.file_io import load_json
        from utils.settings import DEFAULT_FILE, load_settings

        defaults = (load_json(DEFAULT_FILE) or {}).get("smart_money") or {}
        live = (load_settings() or {}).get("smart_money") or {}
        if isinstance(defaults, dict):
            cfg.update(defaults)
        if isinstance(live, dict):
            cfg.update(live)
    except Exception:
        pass
    return cfg


def _safe_int(raw) -> int:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(val):
        return 0
    return int(val)


def _fin_noise_haircut_ratio(r: InvestorDay) -> float:
    """금융투자 노이즈 감쇄율. 스무딩이 꺼지면 기존 이진 0.5/0.0."""
    cfg = _load_cfg()
    institution = _safe_int(getattr(r, "institution", 0))
    fin = _safe_int(getattr(r, "fin_invest", 0))
    if institution == 0 or not fin:
        return 0.0
    ratio = abs(fin) / abs(institution)
    if not math.isfinite(ratio):
        return 0.0
    if not bool(cfg.get("smooth_fin_noise", True)):
        return FIN_NOISE_HAIRCUT if ratio >= FIN_NOISE_SHARE else 0.0
    start = _as_float(cfg.get("fin_noise_start_ratio"), 0.25)
    full = _as_float(cfg.get("fin_noise_full_ratio"), 0.75)
    max_haircut = _as_float(cfg.get("fin_noise_max_haircut"), 0.65)
    if full <= start:
        return max_haircut if ratio >= full else 0.0
    if ratio <= start:
        return 0.0
    if ratio >= full:
        return max_haircut
    return round(max_haircut * (ratio - start) / (full - start), 6)


def _fin_noise(r: InvestorDay) -> bool:
    return _fin_noise_haircut_ratio(r) > 0.0


def amount(r: InvestorDay, key: str) -> int:
    """주체 순매수 금액(백만원). 기관은 금융투자 노이즈 감쇄 후 진성 기관 금액."""
    raw = _safe_int(getattr(r, key, 0))
    if key != "institution":
        return raw
    haircut = _fin_noise_haircut_ratio(r)
    if haircut <= 0:
        return raw
    fin = _safe_int(getattr(r, "fin_invest", 0))
    return raw - int(round(fin * haircut))


def quantity(r: InvestorDay, key: str) -> int:
    """주체 순매수 수량(주). 기관은 금액과 같은 날 같은 비율로 금융투자 수량을 감쇄."""
    raw = _safe_int(getattr(r, f"{key}_qty", 0))
    if key != "institution":
        return raw
    haircut = _fin_noise_haircut_ratio(r)
    if haircut <= 0:
        return raw
    fin_qty = _safe_int(getattr(r, "fin_invest_qty", 0))
    return raw - int(round(fin_qty * haircut))


def purified_days(rows: list[InvestorDay], key: str) -> int:
    return sum(1 for r in rows if _fin_noise_haircut_ratio(r) > 0.0) if key == "institution" else 0


def _avg_haircut(rows: list[InvestorDay], key: str) -> float:
    if key != "institution":
        return 0.0
    vals = [h for r in rows if (h := _fin_noise_haircut_ratio(r)) > 0.0]
    if not vals:
        return 0.0
    return round(sum(vals) / len(vals), 4)


def entity_name(key: str, name: str, rows: list[InvestorDay]) -> str:
    return PURE_INSTITUTION_NAME if purified_days(rows, key) else name


# ---------------------------------------------------------------------------
# 평단가 — 순매수일 VWAP
# ---------------------------------------------------------------------------


def day_vwap(r: InvestorDay) -> float:
    """그날 거래량 가중평균가(원) = 거래대금(백만원) ÷ 거래량. 데이터가 없으면 종가."""
    if r.value > 0 and r.volume > 0:
        return r.value * 1_000_000 / r.volume
    return float(r.close)


def _newest_first(rows: list[InvestorDay]) -> list[InvestorDay]:
    ordered = list(rows)
    if len(ordered) >= 2 and str(ordered[0].dt or "") < str(ordered[-1].dt or ""):
        ordered.reverse()
    return ordered


def _vwap(rows: list[InvestorDay], key: str, *, buy: bool, half_life_days: float | None = None) -> float | None:
    """순매수일(buy) 또는 순매도일 VWAP — Σ(그날 VWAP × |순수량|) ÷ Σ|순수량|. 수량이 없으면 None."""
    sign = 1 if buy else -1
    ordered = _newest_first(rows)
    half = None
    if half_life_days is not None:
        half = max(1.0, _as_float(half_life_days, 20.0))
    picked: list[tuple[float, float]] = []
    for age, row in enumerate(ordered):
        if not (sign * amount(row, key) > 0 and sign * quantity(row, key) > 0):
            continue
        weight = float(abs(quantity(row, key)))
        if half is not None:
            weight *= 0.5 ** (age / half)
        if weight <= 0 or not math.isfinite(weight):
            continue
        price = day_vwap(row)
        if not math.isfinite(price):
            continue
        picked.append((price, weight))
    total = sum(q for _, q in picked)
    if total <= 0:
        return None
    value = sum(p * q for p, q in picked) / total
    return value if math.isfinite(value) else None


def _decay_avg_price(rows: list[InvestorDay], key: str, *, buy: bool) -> float | None:
    cfg = _load_cfg()
    half = _as_float(cfg.get("decay_half_life_days"), 20.0)
    price = _vwap(rows, key, buy=buy, half_life_days=half)
    if price is None:
        return None
    closes = [r.close for r in rows if getattr(r, "close", 0) and r.close > 0]
    if not closes:
        return None
    low, high = min(closes), max(closes)
    if low * 0.9 <= price <= high * 1.1:
        return price
    return None


def _transition_state(side: str, net_amt: int, recent_net_amt: int) -> tuple[float, str]:
    cfg = _load_cfg()
    watch = _as_float(cfg.get("transition_watch_ratio"), 0.18)
    confirm = _as_float(cfg.get("transition_confirm_ratio"), TRANSITION_SHARE)
    if side == SIDE_SELL or net_amt <= 0 or recent_net_amt >= 0:
        return 0.0, "none"
    ratio = min(2.0, -recent_net_amt / net_amt)
    if not math.isfinite(ratio):
        return 0.0, "none"
    ratio = round(ratio, 4)
    if ratio < watch:
        return ratio, "none"
    if ratio < confirm:
        return ratio, "watch"
    return ratio, "confirmed"


def _window(days: list[InvestorDay], key: str) -> list[InvestorDay]:
    rows = list(days)
    if rows and rows[0].provisional:
        head = rows[0]
        if amount(head, key) == 0 or quantity(head, key) == 0:
            rows = rows[1:]
    return rows[:LOOKBACK_DAYS]


def estimate_avg_price(rows: list[InvestorDay], key: str) -> tuple[float | None, str]:
    """(추정 평단가(원), 산출 방식). 순매수일 VWAP(60일) → 범위 이탈 시 최근 20일 순매수일 VWAP
    → 그래도 이탈이면 순매수 금액÷수량(종가 범위 ±10% 안일 때만). 계산할 수 없으면 (None, 사유)."""
    closes = [r.close for r in rows if r.close > 0]
    if not closes:
        return None, "종가 없음"
    low, high = min(closes), max(closes)
    for subset, method in ((rows, METHOD_VWAP), (rows[:MOMENTUM_DAYS], METHOD_VWAP_20)):
        price = _vwap(subset, key, buy=True)
        if price is not None and low <= price <= high:
            return price, method
    amt = sum(amount(r, key) for r in rows)
    qty = sum(quantity(r, key) for r in rows)
    if amt > 0 and qty > 0:
        price = amt * 1_000_000 / qty
        if low * (1 - _PRICE_RANGE_TOLERANCE) <= price <= high * (1 + _PRICE_RANGE_TOLERANCE):
            return price, METHOD_NET
    if not any(amount(r, key) > 0 and quantity(r, key) > 0 for r in rows):
        return None, "수량 데이터 없음"
    return None, "VWAP·순매수 단가가 기간 가격대를 벗어남"


def estimate_sell_price(rows: list[InvestorDay], key: str) -> float | None:
    """순매도일 VWAP(원) — 매도 주체의 매물 출회 가격대(1차 저항) 참고용."""
    return _vwap(rows, key, buy=False)


@dataclass(frozen=True)
class EntityTotal:
    key: str
    name: str
    days: int
    net_amt: int  # 백만원
    net_qty: int  # 주
    sell_price: float | None  # 순매도일 가중평균 단가(원)


def entity_totals(days: list[InvestorDay]) -> list[EntityTotal]:
    """외국인·기관별 60일(부족 시 가용 일수) 누적 순매수 — 주포가 없을 때 근거 표시용."""
    result = []
    for key, name in ENTITIES:
        rows = _window(days, key)
        result.append(
            EntityTotal(
                key=key,
                name=entity_name(key, name, rows),
                days=len(rows),
                net_amt=sum(amount(r, key) for r in rows),
                net_qty=sum(quantity(r, key) for r in rows),
                sell_price=estimate_sell_price(rows, key),
            )
        )
    return result


def identify_main_entity(days: list[InvestorDay]) -> MainEntity | None:
    """60일(부족 시 가용 일수) 주포 — 외국인 vs 진성 기관(금융투자 노이즈 감쇄).

    누적 순매수 금액이 플러스인 주체 중 1위 = 매수 주포(side=buy, avg_price=순매수일 VWAP 평단가).
    플러스인 주체가 없으면 가장 많이 순매도한 주체 = 하방 주포(side=sell, avg_price=순매도일 VWAP).
    최근 20일 순매수(recent_net_amt)도 함께 담아 주포 이탈·교체(transition)를 판정한다.
    데이터 부족이거나 양쪽 모두 0이면 None.
    """
    windows = {key: _window(days, key) for key, _ in ENTITIES}
    totals = {key: sum(amount(r, key) for r in rows) for key, rows in windows.items()}
    candidates = [(key, name) for key, name in ENTITIES if len(windows[key]) >= MIN_DAYS]
    if not candidates:
        return None
    key, name = max(candidates, key=lambda item: totals[item[0]])
    side = SIDE_BUY
    if totals[key] <= 0:
        key, name = min(candidates, key=lambda item: totals[item[0]])
        if totals[key] >= 0:
            return None
        side = SIDE_SELL
    rows = windows[key]
    if side == SIDE_BUY:
        avg_price, method = estimate_avg_price(rows, key)
    else:
        avg_price = estimate_sell_price(rows, key)
        method = METHOD_SELL_VWAP if avg_price is not None else "순매도 수량 데이터 없음"
    other_key, other_name = next(item for item in ENTITIES if item[0] != key)
    recent = rows[:MOMENTUM_DAYS]
    recent_net = sum(amount(r, key) for r in recent)
    other_recent = sum(amount(r, other_key) for r in windows[other_key][:MOMENTUM_DAYS])
    ratio, severity = _transition_state(side, totals[key], recent_net)
    cfg = _load_cfg()
    dual_ratio = 0.0
    dual = False
    if totals[key] > 0 and totals[other_key] > 0:
        dual_ratio = round(totals[other_key] / totals[key], 4)
        dual = dual_ratio >= _as_float(cfg.get("dual_buy_min_ratio"), 0.35)
    handoff = False
    handoff_to = ""
    if side == SIDE_BUY and recent_net < 0 and other_recent > 0:
        if other_recent >= abs(recent_net) * _as_float(cfg.get("handoff_min_ratio"), 0.30):
            handoff = True
            handoff_to = entity_name(other_key, other_name, windows[other_key])
    return MainEntity(
        key=key,
        name=entity_name(key, name, rows),
        days=len(rows),
        start_dt=rows[-1].dt,
        end_dt=rows[0].dt,
        net_amt=totals[key],
        net_qty=sum(quantity(r, key) for r in rows),
        avg_price=avg_price,
        method=method,
        includes_provisional=rows[0].provisional,
        other_name=entity_name(other_key, other_name, windows[other_key]),
        other_amt=totals[other_key],
        side=side,
        purified_days=purified_days(rows, key),
        recent_days=len(recent),
        recent_net_amt=recent_net,
        decay_avg_price=_decay_avg_price(rows, key, buy=(side == SIDE_BUY)),
        transition_ratio=ratio,
        transition_severity=severity,
        dual_buy=dual,
        dual_buy_ratio=dual_ratio if dual else dual_ratio,
        handoff=handoff,
        handoff_to=handoff_to,
        fin_noise_avg_haircut=_avg_haircut(rows, key),
    )


@dataclass(frozen=True)
class RetailCost:
    """개인 20일 순매수 물량의 추정 평단가 — 현재가가 이보다 낮으면 손실 물량(투매 대기 매물)."""

    days: int
    start_dt: str
    end_dt: str
    net_amt: int  # 백만원
    est_qty: int  # 주 (일별 금액 ÷ 종가 환산)
    avg_price: float
    method: str


def estimate_retail_cost(days: list[InvestorDay], n: int = RETAIL_DAYS) -> RetailCost | None:
    """개인 n일(확정치) 순매수가 플러스일 때 추정 평단가. 순매도·데이터 부족·수량 0이면 None."""
    cfg = _load_cfg()
    use_vwap = bool(cfg.get("use_vwap_for_retail", True))

    def _unit(row: InvestorDay) -> float:
        if use_vwap and row.value > 0 and row.volume > 0:
            price = day_vwap(row)
        else:
            price = float(row.close or 0)
        return price if math.isfinite(price) else 0.0

    rows = [d for d in days if not d.provisional and _unit(d) > 0][:n]
    if len(rows) < MIN_DAYS:
        return None
    net_amt = sum(r.individual for r in rows)
    if net_amt <= 0:
        return None
    qtys = [r.individual * 1_000_000 / _unit(r) for r in rows]
    est_qty = sum(qtys)
    price: float | None = None
    method = METHOD_RETAIL_NET
    if est_qty > 0:
        price = net_amt * 1_000_000 / est_qty
        closes = [r.close for r in rows]
        low = min(closes) * (1 - _PRICE_RANGE_TOLERANCE)
        high = max(closes) * (1 + _PRICE_RANGE_TOLERANCE)
        if not low <= price <= high:
            price = None
    if price is None:
        buys = [(r.individual, q) for r, q in zip(rows, qtys) if r.individual > 0]
        buy_qty = sum(q for _, q in buys)
        if buy_qty <= 0:
            return None
        price = sum(amt for amt, _ in buys) * 1_000_000 / buy_qty
        method = METHOD_RETAIL_BUY_DAYS
    return RetailCost(
        days=len(rows),
        start_dt=rows[-1].dt,
        end_dt=rows[0].dt,
        net_amt=net_amt,
        est_qty=round(est_qty),
        avg_price=price,
        method=method,
    )
