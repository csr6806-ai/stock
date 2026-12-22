"""analyze 수급·공매도 심층 스코어 및 텔레그램 리포트.

기본 30점 + 9개 영역 가감점 합계 — 상·하한 없음 (100 초과·0 미만 그대로, 조회 실패 영역은 0점 = 중립).
기본점을 50→30으로 낮추고 영역 배점을 확대해 다이나믹 레인지를 확보한다.
외인·기관·수급 주체·프로그램은 KRX+NXT 통합(키움 HTS 기본 화면과 같은 기준),
외국인 = 외국인 + 기타외국인.
외인·기관·수급 주체·외국인 지분·프로그램은 모두 금액(억원) 기준이며,
'일치' = 금액 ÷ 20일 평균 거래대금 (종목 규모와 무관하게 비교하기 위한 정규화).
투자자 수급 채점은 금일 잠정치를 포함한다. 단 잠정치가 0인 주체는 집계 전으로 보고
그 주체의 최근일·연속·누적 계산에서만 금일을 뺀다 ('금일 잠정치 제외' 표기).
투자자 순매수는 금일(잠정)과 확정치 1·5·20·60일을 기간별 한 줄로 나눠 기준일과 함께 보여준다.

  👑 주포 포지션 (-25~+22) 60일 누적 순매수 금액 1위 주체(외국인/진성 기관)의 순매수일 VWAP 평단가 대비 현재가:
                        (진성 기관 = 기관계 − 금융투자×0.5, 그날 금융투자가 기관계의 50%↑일 때 — smart_money_tracker)
                        +1~+3% & 눌림목(5일 하락 또는 10일 고점 -3%↓) +15 · 눌림 없이 +1~+3% +8 ·
                        0~+1% 지지선 터치 +10 · -3%↓ 이탈 -15,
                        평단가 ±3% 부근에서 당일 프로그램 순매수 또는 대차잔고 감소 +6,
                        주포 3일↑ 연속 대량 순매도(3일 합 0.3일치↑ 또는 60일 누적의 10%↑) &
                        현재가 ≤ 평단가 +5% -10  (평단가 계산: trading/smart_money_tracker.py)
                        강도 = 60일 누적 순매수 금액 ÷ 20일 평균 거래대금(일치):
                        주포 순매수 1.0일치 미만이면 위 지지선 점수를 비례 축소(×강도),
                        20일 모멘텀: 60일 주포가 최근 20일 60일 누적의 30%↑ 순매도 → 주포 이탈·교체 진행 중,
                        지지선 가산점(+) ×0.5 로 제한,
                        외인+기관 합산이 순매도면 0.2일치 미만 0 · 3.0일치↑ -25 · 사이 비례 감점 (영역 하한 -25)
                        순매수 주체가 없으면 최대 순매도 주체 = 하방 주포 (같은 합산 순매도 감점),
                        하방 주포의 순매도일 VWAP = 1차 저항선
  🏢 외인·기관 (±22)   최근 확정일 양매수 +12 / 양매도 -12, 엇갈리면 각각 순매수 +4 / 순매도 -4,
                        3일↑ 연속 매수 +3 / 매도 -3 (각각),
                        20일 외인+기관 순매수 금액: ≥1.0일치 +5 · ≥0.3 +3 · ≤-0.3 -3 · ≤-1.0 -5
  🧩 수급 주체 (-9~+9)  연기금 20일 순매수 금액 +3 / 순매도 -2,
                        개인만 순매수(외인+기관 순매도) -4 · 외인+기관이 개인 물량 흡수 +3,
                        주가 20일 -3%↓인데 외인+기관 0.3일치↑ 매집 +4 · 주가 +3%↑인데 -0.3일치↓ 이탈 -4
  💣 개인 매물대 (-12~0) 개인 20일 순매수 추정 평단(일별 금액÷종가 환산)보다 현재가가 낮으면
                        개인 순매수 규모 ≥1.0일치 -12 · ≥0.5 -8 · ≥0.2 -4 (투매 리스크)
  🌏 외국인 지분 (-5~+4) 보유금액 20일 변화(보유주식 증감 × 현재가):
                        ≥1.0일치 +4 · ≥0.3 +2 · ≤-0.3 -2 · ≤-1.0 -4, 한도소진률 95%↑ -1
  💻 프로그램 (±12)     최근일 순매수 금액 ±4, 5일 합계 ±4, 20일 합계 ±3, 3일↑ 연속 ±3
  📉 공매도 (-22~+25)   최근 비중 <1% +4 · ≥3% -4 · ≥5% -8,
                        5일 평균 ÷ 20일 평균: ≥2.0배(5일 평균 1%↑) -8 · ≥1.3배 -4 · ≤0.7배 +3,
                        20일 공매도 평균단가(2차 저항) 대비 현재가: 아래 -7(공매도 수익 구간) ·
                        +1%↑ 상향 돌파 +20(숏커버링 기대) · 0~+1% 돌파 시험 0
  🏦 대차잔고 (-6~+5)   20일 증감: ≤-10% +5 · ≤-3% +3 · ≥+3% -3 · ≥+10% -5, 상장주식 대비 5%↑ -1
  💳 신용잔고 (-6~+3)   잔고율 <1% +2 · ≥5% -3 · ≥8% -4,
                        20일 증감 ≥+15% & 주가 하락 -3 · ≥+25% -2 · ≤-15% +2
결론: 60점↑ 매수 긍정적 / 45~59 관망 / 45 미만 주의 (POSITIVE_MIN · NEUTRAL_MIN, utils/tg_format.py)

핵심 타점은 추세별로 다르게 보인다: 매수 주포가 있으면 지지선(평단가·현재가와의 거리),
하방 주포만 있으면 저항선·매물대(1차 하방 주포 평단 · 2차 공매도 평단 · 개인 20일 평단).

리포트는 텔레그램 HTML: 요약(점수·결론·주포 핵심 타점)과 요인은 굵게·색 이모지로 바로 보이고,
영역별 상세는 접기 인용(눌러서 펼치기). 고정폭(<pre>)은 텔레그램에서 글꼴·크기가 달라 보여 쓰지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from trading.ai_news_analyzer import NewsScore, combine_total, news_panel_html
from trading.kiwoom_tr_manager import TR_LABELS, FlowData
from trading.smart_money_tracker import (
    FIN_NOISE_HAIRCUT,
    LOOKBACK_DAYS,
    METHOD_NET,
    MIN_DAYS,
    RETAIL_DAYS,
    TRANSITION_SHARE,
    MainEntity,
    RetailCost,
    amount,
    entity_totals,
    estimate_retail_cost,
    identify_main_entity,
)
from utils.tg_format import NEUTRAL_MIN, POSITIVE_MIN, bold, esc, fold, italic, level_icon, point_icon, under

BASE_SCORE = 30  # 기본점 다이어트(구 50) — 요인 배점 확대로 변별력 확보

_STREAK_DAYS = 3
_TOP_FACTORS = 4
_MAX_WATCH = 4

_SUPPORT_LOW, _SUPPORT_HIGH = 1.0, 3.0  # 지지선 근접 구간(평단가 대비 %)
_BREAK_PCT = -3.0
_NEAR_PCT = 3.0
_THREAT_PCT = 5.0
_PULLBACK_PCT = 3.0  # 10일 최고 종가 대비 하락폭
_EXODUS_AVG_DAYS = 0.3
_EXODUS_SHARE = 0.10
# 주포 지지선 배점 — 외인·기관 확대 배점과 맞춤 (-25~+22)
_PTS_PULLBACK = 15
_PTS_ABOVE = 8
_PTS_TOUCH = 10
_PTS_BREAK = -15
_PTS_REBOUND = 6
_PTS_EXODUS = -10
_PTS_SELL_MAX = -25  # 외인+기관 60일 합산 순매도 압력 최대 감점 (주포 포지션 영역 하한)
_TRANSITION_CAP = 0.5  # 주포 이탈·교체 진행 중이면 지지선 가산점(+)을 이 비율로 제한
# 강도 = 60일 누적 순매수 금액 ÷ 20일 평균 거래대금(일치) — 경계에서 점수가 튀지 않도록 비례 배점
_SELL_DEAD_DAYS = 0.2  # 합산 순매도가 이 미만이면 사실상 중립 → 0점
_SELL_FULL_DAYS = 3.0  # 합산 순매도가 이 이상이면 -25 (사이는 비례)
_LEADER_FULL_DAYS = 1.0  # 매수 주포 순매수가 이 이상이어야 지지선 점수 100% 반영 (미만은 비례 축소)

# 개인 손실 물량(현재가 < 개인 20일 평단): 순매수 금액 ÷ 20일 평균 거래대금(일치) 규모별 감점
_RETAIL_PTS: tuple[tuple[float, int], ...] = ((1.0, -12), (0.5, -8), (0.2, -4))

_PTS_SHORT_UNDER = -7  # 현재가 < 20일 공매도 평단 (공매도 세력 수익 구간)
_PTS_SHORT_BREAKOUT = 20  # 현재가가 공매도 평단 상향 돌파 (숏커버링 기대)
_SHORT_BREAKOUT_PCT = 1.0  # 돌파 확인 여유폭(%) — 0~+1%는 돌파 시험(0점)

CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("leader", "주포 포지션", ""),
    ("smart", "외인·기관", ""),
    ("detail", "수급 주체", ""),
    ("retail", "개인 매물대", ""),
    ("foreign", "외국인 지분", ""),
    ("program", "프로그램", ""),
    ("short", "공매도", ""),
    ("lending", "대차잔고", ""),
    ("credit", "신용잔고", ""),
)
_CATEGORY_LABEL = {key: label for key, label, _ in CATEGORIES}


@dataclass(frozen=True)
class Factor:
    category: str
    points: int
    text: str
    watch: str = ""


@dataclass
class Section:
    key: str
    lines: list[str]
    summary: str
    available: bool = True
    rows: list[tuple[str, str]] = field(default_factory=list)  # 접지 않고 보여줄 (굵은 라벨, 내용) 행
    rows_title: str = ""

    @property
    def title(self) -> str:
        return _CATEGORY_LABEL[self.key]

    @property
    def icon(self) -> str:
        return next(icon for key, _, icon in CATEGORIES if key == self.key)


@dataclass
class SmartScore:
    total: int
    conclusion: str
    sections: list[Section]
    factors: list[Factor]
    missing: list[str] = field(default_factory=list)
    leader: MainEntity | None = None  # 매수 주포(지지선)만
    leader_gap: float | None = None  # 현재가의 주포 평단가 대비 괴리율(%)
    leader_distance: str = ""
    seller: MainEntity | None = None  # 주도 매수 주체가 없을 때의 하방 주포(1차 저항)
    retail: RetailCost | None = None  # 개인 20일 매물대
    short_avg: float | None = None  # 20일 공매도 평균단가(2차 저항)
    price: int = 0

    @property
    def downtrend(self) -> bool:
        """주도 매수 주체 없이 하방 주포만 있는 하락·매도 추세."""
        return self.leader is None and self.seller is not None

    def points(self, category: str) -> int:
        return sum(f.points for f in self.factors if f.category == category)

    @property
    def raw(self) -> int:
        """기본 BASE_SCORE + 가감점 합계 (총점과 같음 — 상·하한 없음)."""
        return BASE_SCORE + sum(f.points for f in self.factors)

    @property
    def positives(self) -> list[Factor]:
        return sorted((f for f in self.factors if f.points > 0), key=lambda f: -f.points)

    @property
    def negatives(self) -> list[Factor]:
        return sorted((f for f in self.factors if f.points < 0), key=lambda f: f.points)


@dataclass(frozen=True)
class _Series:
    """투자자 한 주체의 일별 순매수 금액(최신→과거).

    오늘 잠정치는 포함하되, 잠정치가 0이면 집계 전으로 보고 이 주체에서만 오늘을 뺀다.
    """

    values: list[int]
    dates: list[str]
    provisional: bool  # values[0] 이 금일 잠정치
    skipped: bool  # 금일 잠정치가 0이라 제외

    @property
    def note(self) -> str:
        return " (금일 잠정치 제외)" if self.skipped else ""

    @property
    def latest_label(self) -> str:
        return "금일" if self.provisional else f"최근일({_short_date(self.dates[0])})"

    def sum(self, n: int) -> int:
        return sum(self.values[:n])


def _series(days: list, attr: str, *, pure: bool = False) -> _Series:
    """pure: 주포 판정과 같은 순도 보정 금액(기관 = 진성 기관)."""
    values = [amount(d, attr) if pure else getattr(d, attr) for d in days]
    dates = [d.dt for d in days]
    if days and days[0].provisional:
        if values[0] == 0:
            return _Series(values[1:], dates[1:], False, True)
        return _Series(values, dates, True, False)
    return _Series(values, dates, False, False)


@dataclass
class _Context:
    price: int
    ret: dict[int, float]
    avg_value20: float  # 20일 평균 거래대금(백만원, 확정일 기준)
    smart20_days: float | None  # 20일 외인+기관 순매수 금액 ÷ 20일 평균 거래대금
    smart20_amt: int  # 백만원
    foreign: _Series
    institution: _Series

    def days_of(self, amount_million: float) -> float | None:
        return amount_million / self.avg_value20 if self.avg_value20 > 0 else None


# ---------------------------------------------------------------------------
# 공통 헬퍼
# ---------------------------------------------------------------------------


def _streak(values: list[int]) -> int:
    """최근일부터 같은 방향 연속 일수. 매수 +N, 매도 -N, 최근일 0이면 0."""
    if not values or values[0] == 0:
        return 0
    sign = 1 if values[0] > 0 else -1
    count = 0
    for value in values:
        if value * sign <= 0:
            break
        count += 1
    return sign * count


def _flow_label(values: list[int]) -> str:
    streak = _streak(values)
    if streak == 0:
        return "중립"
    side = "매수" if streak > 0 else "매도"
    if abs(streak) >= 2:
        return f"연속 {side}중 {abs(streak)}일"
    prev = values[1] if len(values) > 1 else 0
    if prev * streak < 0:
        return f"{side} 전환"
    return f"순{side}"


def _short_date(dt: str) -> str:
    return f"{dt[4:6]}/{dt[6:8]}" if len(dt) == 8 else dt


def _fmt_krw_million(amount: float, signed: bool = True) -> str:
    """백만원 단위 금액 → '+12.3억' / '-2.31조' / '+0.05억'."""
    sign = "+" if signed else ""
    eok = amount / 100
    if abs(eok) >= 10_000:
        return f"{eok / 10_000:{sign},.2f}조"
    if abs(eok) < 1:
        return f"{eok:{sign}.2f}억"
    return f"{eok:{sign},.1f}억"


def _fmt_won(won: float, signed: bool = True) -> str:
    return _fmt_krw_million(won / 1_000_000, signed)


def _fmt_shares(qty: int, signed: bool = True) -> str:
    """주 → '+1,234주' / '+75.1만주' / '+27.14억주'."""
    sign = "+" if signed else ""
    if abs(qty) >= 100_000_000:
        return f"{qty / 100_000_000:{sign},.2f}억주"
    if abs(qty) >= 10_000:
        return f"{qty / 10_000:{sign},.1f}만주"
    return f"{qty:{sign},}주"


def _change_pct(new: float, old: float) -> float | None:
    return (new / old - 1) * 100 if old else None


def _is_intraday(dt: str) -> bool:
    now = datetime.now()
    return dt == now.strftime("%Y%m%d") and (now.hour, now.minute) < (15, 30)


def _missing(key: str, tr: str) -> Section:
    return Section(key, [f"데이터 없음 ({tr}) — 중립(0점) 처리"], "데이터 없음", available=False)


def _context(data: FlowData) -> _Context:
    closes = [close for _, close in data.prices]
    price = data.current_price or (closes[0] if closes else 0)
    ret = {
        n: (price / closes[n] - 1) * 100
        for n in (5, 20, 60)
        if len(closes) > n and closes[n] > 0 and price > 0
    }
    # 거래대금 평균은 장중 누적치(오늘)를 빼고 확정일로만 계산
    confirmed = [d for d in data.investor if not d.provisional][:20]
    values = [d.value for d in confirmed] or [d.volume * d.close / 1_000_000 for d in data.program[:20]]
    avg_value20 = sum(values) / len(values) if values else 0.0
    foreign = _series(data.investor, "foreign")
    institution = _series(data.investor, "institution")
    smart20_amt = foreign.sum(20) + institution.sum(20)
    smart20_days = smart20_amt / avg_value20 if data.investor and avg_value20 > 0 else None
    return _Context(price, ret, avg_value20, smart20_days, smart20_amt, foreign, institution)


def _amount_tag(series: _Series) -> str:
    """최근일 금액에 날짜 표기 — '금일 -46.5억' / '10/06 -108.0억'."""
    day = "금일" if series.provisional else _short_date(series.dates[0])
    return f"{day} {_fmt_krw_million(series.values[0])}"



_FLOW_ROWS = (("외국인", "foreign"), ("기관", "institution"), ("개인", "individual"))


def _flow_rows(provisional, confirmed: list) -> list[tuple[str, str]]:
    """기간별 외국인·기관·개인 순매수(억원) — (기간·기준일, 금액) 행.
    금일 잠정치와 확정치 1/5/20일을 나누고, 고정폭 표 없이 일반 글자 크기로 보이도록 한 줄씩 만든다."""
    rows: list[tuple[str, str]] = []
    if provisional is not None:
        cells = []
        for name, attr in _FLOW_ROWS:
            value = getattr(provisional, attr)
            cells.append(f"{name} {value / 100:+,.1f}" if value else f"{name} 집계전")
        rows.append((f"금일({_short_date(provisional.dt)} 잠정)", " · ".join(cells)))
    end = _short_date(confirmed[0].dt) if confirmed else ""
    for n in (1, 5, 20, 60):
        if len(confirmed) < n:
            break
        span = end if n == 1 else f"{_short_date(confirmed[n - 1].dt)}~{end}"
        cells = [f"{name} {sum(getattr(d, attr) for d in confirmed[:n]) / 100:+,.1f}" for name, attr in _FLOW_ROWS]
        rows.append((f"{n}일({span})", " · ".join(cells)))
    return rows


# ---------------------------------------------------------------------------
# 영역별 분석
# ---------------------------------------------------------------------------


def _support_gap(leader: MainEntity | None, price: int) -> float | None:
    if leader is None or not leader.avg_price or price <= 0:
        return None
    return (price / leader.avg_price - 1) * 100


def _is_pullback(data: FlowData, ctx: _Context) -> bool:
    """5일 수익률 하락 또는 10일 최고 종가 대비 _PULLBACK_PCT% 이상 하락."""
    closes = [close for _, close in data.prices[:10]] + [ctx.price]
    peak = max(closes)
    return ctx.ret.get(5, 0.0) < 0 or (peak > 0 and ctx.price <= peak * (1 - _PULLBACK_PCT / 100))


def _distance_text(gap: float, pullback: bool) -> str:
    head = f"평단가 대비 {gap:+.1f}%"
    if _SUPPORT_LOW <= gap <= _SUPPORT_HIGH:
        return f"{head} 근접! 반등 유력" if pullback else f"{head} · 지지선 위 안착"
    if 0 <= gap < _SUPPORT_LOW:
        return f"{head} · 지지선 터치 (이탈 주의)"
    if _BREAK_PCT < gap < 0:
        return f"{head} · 지지선 시험 중 (-3% 이탈 시 감점)"
    if gap <= _BREAK_PCT:
        return f"{head} 하향 이탈! 매물대 저항 전환 위험"
    if gap <= 10:
        return f"{head} · 지지선 위 (눌림 시 +1~+3% 매수 구간)"
    return f"{head} · 지지선과 거리 멂"


def _rule(hit: bool, points: int, text: str) -> str:
    """채점 근거 한 줄 — ● 적용 / ○ 미적용."""
    return f"{'●' if hit else '○'} {points:+d} {text}"


def _band_name(gap: float) -> str:
    if gap <= _BREAK_PCT:
        return "이탈 구간(-3% 이하)"
    if gap < 0:
        return "지지선 시험 구간(-3~0%, 가감 없음)"
    if gap < _SUPPORT_LOW:
        return "지지선 터치 구간(0~+1%)"
    if gap <= _SUPPORT_HIGH:
        return "지지선 근접 구간(+1~+3%)"
    return "지지선 위(+3% 초과, 가감 없음)"


def _leader_absent(data: FlowData) -> Section:
    """주포를 정할 수 없을 때(데이터 부족 또는 외국인·기관 누적 0) → 0점."""
    if len(data.investor) < MIN_DAYS:
        reason = f"데이터 부족 ({len(data.investor)}일 < 최소 {MIN_DAYS}일)"
    else:
        reason = "외국인·기관 누적 순매수 모두 0"
    return Section("leader", [f"주포 식별 불가 — {reason} → 0점"], f"주포 없음 ({reason})", rows=[("판정", f"{reason} → 0점")])


def _recent_line(series: _Series, label: str) -> str:
    recent = " / ".join(
        f"{_short_date(dt)}{'잠정' if idx == 0 and series.provisional else ''} {value / 100:+,.1f}"
        for idx, (dt, value) in enumerate(zip(series.dates[:_STREAK_DAYS], series.values[:_STREAK_DAYS]))
    )
    return f"[{label} 최근 {_STREAK_DAYS}일(억원)] {recent}{series.note}" if recent else ""


def _sell_points(days: float | None) -> int:
    """외인+기관 합산 순매도 강도(일치) → 0 ~ _PTS_SELL_MAX(-25). 0.2일치 미만 0, 3.0일치↑ -25, 사이는 비례."""
    if days is None or days < _SELL_DEAD_DAYS:
        return 0
    return max(_PTS_SELL_MAX, round(_PTS_SELL_MAX * days / _SELL_FULL_DAYS))


def _sell_pressure(ctx: _Context, entity: MainEntity) -> tuple[int, float | None]:
    """(외인+기관 60일 합산 순매도 금액(백만원, 순매수면 0), 강도(일치))."""
    net_sell = max(0, -(entity.net_amt + entity.other_amt))
    return net_sell, ctx.days_of(net_sell)


def _sell_rule_text(days: float | None) -> str:
    if days is None:
        return "강도 산출 불가 (평균 거래대금 없음) → 0점"
    return (
        f"평균 거래대금 {days:.2f}일치 → {_sell_points(days):+d}점 "
        f"({_SELL_DEAD_DAYS}일치 미만 0 · {_SELL_FULL_DAYS}일치↑ {_PTS_SELL_MAX} · 사이 비례)"
    )


def _above_text(level: float, price: int) -> str:
    """저항선이 현재가보다 몇 % 위에 있는지 — 아래면 돌파 상태."""
    if price <= 0:
        return ""
    if level > price:
        return f"현재가보다 +{(level / price - 1) * 100:.1f}% 위"
    return f"현재가 아래 {(level / price - 1) * 100:+.1f}% · 돌파 상태"


def _section_seller(data: FlowData, ctx: _Context, seller: MainEntity) -> tuple[Section, list[Factor]]:
    """주도 매수 주체 없이 하방 주포만 있을 때: 외인+기관 합산 순매도 강도 비례 감점(0~-20)
    + 하방 주포 순매도 단가 = 1차 저항."""
    totals = entity_totals(data.investor)
    span = f"{seller.days}일"
    amt = _fmt_krw_million(seller.net_amt)
    net_sell, days = _sell_pressure(ctx, seller)
    pts = _sell_points(days)
    lines = [
        f"[주포 식별] {span} 누적 순매수가 플러스(+)인 주체 없음 → 최대 순매도 주체 = 하방 주포",
        *[
            f"  {t.name} {_fmt_krw_million(t.net_amt)}"
            + (f" ({_fmt_shares(t.net_qty)})" if t.net_qty else "")
            + (" ← 하방 주포" if t.key == seller.key else "")
            for t in totals
        ],
    ]
    resistance = seller.resistance
    if resistance and ctx.price:
        lines += [
            f"[1차 저항] {resistance:,.0f}원 = {seller.name} {seller.method} 단가 (반등 시 매물 출회 가격대)",
            f"  현재가 {ctx.price:,}원 → 저항선이 {_above_text(resistance, ctx.price)}",
        ]
    else:
        lines.append(f"[1차 저항] 산출 불가 ({seller.method})")
    lines += [
        "[채점 근거] ● 적용 / ○ 미적용",
        _rule(pts < 0, pts, f"외인+기관 {span} 합산 순매도 {_fmt_krw_million(-net_sell)} 하방 압력"),
        f"    {_sell_rule_text(days)}",
        "[해제 조건] 합산 순매도 축소 시 감점 비례 감소 · 외국인 또는 기관 누적 순매수 전환 시 지지선 채점으로 이어짐",
    ]
    series = _series(data.investor, seller.key, pure=True)
    recent = _recent_line(series, "하방 주포")
    if recent:
        lines.append(recent)
    factors = []
    if pts < 0:
        factors.append(
            Factor(
                "leader",
                pts,
                f"{span} 주도 매수 주체 없음 — 하방 주포 {seller.name} {amt} 순매도"
                + (f" (외인+기관 {days:.2f}일치)" if days is not None else ""),
                f"하방 주포({seller.name}) 평단 {resistance:,.0f}원(1차 저항) 돌파 여부"
                if resistance
                else f"{seller.name} {span} 누적 순매수 전환 여부",
            )
        )
    summary = (
        f"{span} 하방 주포 {seller.name} {amt}"
        + (f" · 1차 저항 {resistance:,.0f}원" if resistance else "")
        + f" (주포점수: {pts:+d}점/하방)"
    )
    strength = f"{days:.2f}일치" if days is not None else "강도 산출 불가"
    verdict = (
        f"주도 매수 주체 없음 · 하방 주포 {seller.name}({span} {amt}) · 합산 순매도 {strength} → {pts:+d}점"
        + (" (규모 미미, 중립)" if pts == 0 else "")
    )
    return Section("leader", lines, summary, rows=[("판정", verdict)]), factors


def _section_retail(data: FlowData, ctx: _Context, retail: RetailCost | None) -> tuple[Section, list[Factor]]:
    """개인 20일 순매수 물량의 추정 평단 대비 현재가 — 손실 구간이면 물량 규모에 비례해 감점."""
    if not data.investor:
        return _missing("retail", "ka10059"), []
    if retail is None:
        confirmed = [d for d in data.investor if not d.provisional][:RETAIL_DAYS]
        net = sum(d.individual for d in confirmed)
        if net <= 0 and len(confirmed) >= MIN_DAYS:
            reason = f"{RETAIL_DAYS}일 개인 순매도 {_fmt_krw_million(net)} — 개인 손실 물량 부담 없음"
            summary = f"{RETAIL_DAYS}일 개인 {_fmt_krw_million(net)} (순매도)"
        else:
            reason = "개인 평단가 산출 불가 (데이터 부족)"
            summary = "개인 평단 산출 불가"
        return Section("retail", [f"{reason} → 0점"], summary, rows=[("판정", f"{reason} → 0점")]), []

    avg = retail.avg_price
    gap = (ctx.price / avg - 1) * 100 if avg > 0 and ctx.price else None
    size = ctx.days_of(retail.net_amt)
    loss = gap is not None and gap < 0
    pts = 0
    if loss and size is not None:
        pts = next((p for threshold, p in _RETAIL_PTS if size >= threshold), 0)

    factors: list[Factor] = []
    if pts:
        factors.append(
            Factor(
                "retail",
                pts,
                f"개인 대량 손실 구간 — 투매 리스크 ({RETAIL_DAYS}일 개인 {_fmt_krw_million(retail.net_amt)}, "
                f"평단 {avg:,.0f}원 대비 {gap:+.1f}%)",
                f"개인 평단 {avg:,.0f}원 회복 여부",
            )
        )
    period = f"{_short_date(retail.start_dt)}~{_short_date(retail.end_dt)}"
    size_text = f"평균 거래대금 {size:.2f}일치" if size is not None else "거래대금 데이터 없음"
    lines = [
        f"[개인 {retail.days}일] {period} 순매수 {_fmt_krw_million(retail.net_amt)} · 추정 {_fmt_shares(retail.est_qty)}",
        f"[평단가] {avg:,.0f}원 ({retail.method})",
        f"[현재 위치] {ctx.price:,}원 = 평단가 대비 {gap:+.1f}% → {'손실 구간' if loss else '수익 구간'}"
        if gap is not None
        else "[현재 위치] 현재가 없음",
        f"[물량 규모] {size_text}",
        "[채점 근거] ● 적용 / ○ 미적용 (현재가 < 개인 평단일 때만)",
        *[
            _rule(pts == p, p, f"손실 구간 & 개인 순매수 {threshold:.1f}일치 이상")
            for threshold, p in _RETAIL_PTS
        ],
    ]
    if not loss:
        lines.append("  현재가 ≥ 개인 평단 → 수익 구간이라 투매 압력 낮음 = 0점")
    state = "손실중" if loss else "수익 구간"
    summary = f"{retail.days}일 개인 평단 {avg:,.0f}원 · 현재 {gap:+.1f}% {state}" if gap is not None else "개인 평단 산출"
    verdict = f"개인 {retail.days}일 평단 {avg:,.0f}원 대비 {gap:+.1f}% · {size_text}" if gap is not None else summary
    verdict += f" → {pts:+d}점"
    return Section("retail", lines, summary, rows=[("판정", verdict)]), factors


def _oppose(ctx: _Context, leader: MainEntity, base_total: int) -> tuple[list[str], Factor | None]:
    """매수 주포가 있어도 반대 주체 순매도가 더 커 외인+기관 합산이 순매도면 그 강도만큼 감점 (영역 하한 -20).
    하방 주포 채점과 같은 식이라 주포가 순매수↔순매도로 바뀌는 경계에서 점수가 이어진다."""
    net_sell, days = _sell_pressure(ctx, leader)
    if net_sell <= 0:
        return [_rule(False, 0, f"반대 주체({leader.other_name}) 순매도 우세 — 외인+기관 합산 순매수, 해당 없음")], None
    pts = max(_sell_points(days), _PTS_SELL_MAX - base_total) if _sell_points(days) else 0
    text = f"반대 주체({leader.other_name}) 순매도 우세 — 외인+기관 합산 {_fmt_krw_million(-net_sell)} 순매도"
    lines = [_rule(pts < 0, pts, text), f"    {_sell_rule_text(days)}"]
    if pts >= 0:
        return lines, None
    strength = f" ({days:.2f}일치)" if days is not None else ""
    return lines, Factor("leader", pts, text + strength, f"{leader.other_name} 순매도 멈춤 여부")


def _cap_transition(factors: list[Factor]) -> list[Factor]:
    """주포 이탈·교체 진행 중 — 지지선 가산점(+)만 _TRANSITION_CAP 으로 제한 (감점은 그대로)."""
    capped = [
        Factor(f.category, round(f.points * _TRANSITION_CAP), f"{f.text} (주포 이탈·교체 ×{_TRANSITION_CAP:g})", f.watch)
        if f.points > 0
        else f
        for f in factors
    ]
    return [f for f in capped if f.points]


def _band_short(gap: float) -> str:
    if gap <= _BREAK_PCT:
        return "이탈"
    if gap < 0:
        return "지지선 시험"
    if gap < _SUPPORT_LOW:
        return "지지선 터치"
    if gap <= _SUPPORT_HIGH:
        return "지지선 근접"
    return "지지선 위"


def _scale_by_strength(factors: list[Factor], conf: float) -> list[Factor]:
    """주포 순매수 강도가 약하면 지지선 점수를 비례 축소 (0점이 된 요인은 제외)."""
    if conf >= 1:
        return factors
    scaled = [Factor(f.category, round(f.points * conf), f"{f.text} (주포 강도 ×{conf:.2f})", f.watch) for f in factors]
    return [f for f in scaled if f.points]


def _section_leader(
    data: FlowData, ctx: _Context, leader: MainEntity | None
) -> tuple[Section, list[Factor]]:
    if not data.investor:
        return _missing("leader", "ka10059"), []
    if leader is None:
        return _leader_absent(data), []
    if leader.is_seller:
        return _section_seller(data, ctx, leader)

    period = f"{_short_date(leader.start_dt)}~{_short_date(leader.end_dt)}"
    if leader.includes_provisional:
        period += " (금일 잠정 포함)"
    span = f"{leader.days}일" + (f" ({LOOKBACK_DAYS}일 미만 → 가용 일수로 보정)" if leader.adjusted else "")
    lines = [
        f"[주포 식별] {span} 누적 순매수 금액 1위 · 기간 {period}",
        f"  {leader.name} {_fmt_krw_million(leader.net_amt)}"
        + (f" ({_fmt_shares(leader.net_qty)})" if leader.net_qty else "")
        + " ← 주포",
        f"  {leader.other_name} {_fmt_krw_million(leader.other_amt)}",
    ]
    if leader.purified_days:
        lines.append(
            f"[수급 순도] 금융투자 비중 50%↑인 {leader.purified_days}일은 금융투자 ×{FIN_NOISE_HAIRCUT:g} 감쇄 → 진성 기관 기준"
        )
    recent_ratio = -leader.recent_net_amt / leader.net_amt * 100 if leader.net_amt > 0 else 0.0
    lines.append(
        f"[20일 모멘텀] {leader.name} 최근 {leader.recent_days}일 {_fmt_krw_million(leader.recent_net_amt)}"
        + (
            f" — 60일 누적의 {recent_ratio:.0f}% 순매도 → 주포 이탈·교체 진행 중 (지지선 가산점 ×{_TRANSITION_CAP:g})"
            if leader.transition
            else f" → 주포 유지 (20일 순매도가 60일 누적의 {TRANSITION_SHARE:.0%}↑면 이탈·교체 판정)"
        )
    )
    if getattr(leader, "dual_buy", False):
        lines.append(f"[수급 구조] 쌍끌이(비율 {leader.dual_buy_ratio:.0%})")
    if getattr(leader, "handoff", False):
        lines.append(f"[수급 구조] 손바뀜 흡수({leader.handoff_to})")
    if getattr(leader, "transition_severity", "") == "watch":
        lines.append(f"[이탈 상태] 이탈 주의({leader.transition_ratio:.0%})")
    decay = getattr(leader, "decay_avg_price", None)
    if decay and leader.avg_price:
        gap_decay = abs(decay / leader.avg_price - 1.0) * 100.0
        if gap_decay >= 2.0:
            lines.append(f"[평단가] 최근감쇠 평단가 {decay:,.0f}원 (기존 평단 대비 {gap_decay:.1f}%)")
    buy_days = ctx.days_of(leader.net_amt)
    conf = 1.0 if buy_days is None else min(1.0, buy_days / _LEADER_FULL_DAYS)
    strength_line = (
        f"[주포 강도] {leader.name} 순매수 = 평균 거래대금 {buy_days:.2f}일치 → 지지선 점수 ×{conf:.2f} "
        f"({_LEADER_FULL_DAYS}일치↑ 100%, 미만은 비례 축소)"
        if buy_days is not None
        else "[주포 강도] 평균 거래대금 없음 → 보정 없이 100% 반영"
    )
    gap = _support_gap(leader, ctx.price)
    if gap is None or leader.avg_price is None:
        oppose_lines, oppose = _oppose(ctx, leader, 0)
        pts = oppose.points if oppose else 0
        lines += [f"[평단가] 산출 불가 ({leader.method}) → 지지선 0점", "[채점 근거] ● 적용 / ○ 미적용", *oppose_lines]
        summary = f"{leader.days}일 주포 {leader.name} · 평단가 산출 불가"
        verdict = f"평단가 산출 불가 ({leader.method})" + (f" · 반대 주체 순매도 우세({pts:+d})" if pts else "") + f" → {pts:+d}점"
        return Section("leader", lines, summary, rows=[("판정", verdict)]), [oppose] if oppose else []

    avg = leader.avg_price
    pullback = _is_pullback(data, ctx)
    if leader.vwap:
        formula = f"{leader.method} — Σ(그날 거래대금÷거래량 × 순매수 수량) ÷ Σ순매수 수량"
    elif leader.method == METHOD_NET:
        formula = (
            f"{_fmt_krw_million(leader.net_amt, signed=False)} ÷ {_fmt_shares(leader.net_qty, signed=False)}"
            " (VWAP 가 기간 종가 범위를 벗어나 순매수 금액÷수량으로 대체)"
        )
    else:
        formula = leader.method
    lines += [
        f"[평단가] {avg:,.0f}원 = {formula}",
        f"[현재 위치] {ctx.price:,}원 = 평단가 대비 {gap:+.1f}% → {_band_name(gap)}",
        f"  이탈선(-3%) {avg * 0.97:,.0f}원 · 지지 구간(+1~+3%) {avg * 1.01:,.0f}~{avg * 1.03:,.0f}원",
    ]

    factors: list[Factor] = []
    tag = f"주포({leader.name}) 평단가 {avg:,.0f}원 대비 {gap:+.1f}%"
    in_band = _SUPPORT_LOW <= gap <= _SUPPORT_HIGH
    touch = 0 <= gap < _SUPPORT_LOW
    broken = gap <= _BREAK_PCT
    if in_band and pullback:
        factors.append(Factor("leader", _PTS_PULLBACK, f"{tag} 눌림목 — 지지선 근접, 반등 유력"))
    elif in_band:
        factors.append(Factor("leader", _PTS_ABOVE, f"{tag} 지지선 위 안착"))
    elif touch:
        factors.append(Factor("leader", _PTS_TOUCH, f"{tag} 지지선 터치"))
    elif broken:
        factors.append(
            Factor(
                "leader", _PTS_BREAK, f"{tag} 하향 이탈 — 매물대 저항 전환 위험", f"주포 평단가 {avg:,.0f}원 회복 여부"
            )
        )

    near = -_NEAR_PCT < gap <= _NEAR_PCT
    prog = data.program[0] if data.program else None
    prog_today = prog is not None and bool(data.prices) and prog.dt == data.prices[0][0]
    lend = data.lending[0] if data.lending else None
    signals: list[str] = []
    if prog_today and prog.net_amt > 0:
        signals.append(f"당일 프로그램{' 장중' if _is_intraday(prog.dt) else ''} 순매수 {_fmt_krw_million(prog.net_amt)}")
    if lend and lend.change < 0:
        signals.append(f"대차잔고 {_short_date(lend.dt)} {_fmt_shares(lend.change)}")
    rebound = near and bool(signals)
    if rebound:
        factors.append(Factor("leader", _PTS_REBOUND, "지지선 부근 반등 신호: " + " · ".join(signals)))

    series = _series(data.investor, leader.key, pure=True)
    streak = _streak(series.values)
    sold = -series.sum(_STREAK_DAYS) if streak <= -_STREAK_DAYS else 0
    sold_days = ctx.days_of(sold) if sold else None
    share = sold / leader.net_amt if sold and leader.net_amt > 0 else 0.0
    heavy = (sold_days is not None and sold_days >= _EXODUS_AVG_DAYS) or share >= _EXODUS_SHARE
    exodus = bool(sold) and heavy and gap <= _THREAT_PCT
    if exodus:
        factors.append(
            Factor(
                "leader",
                _PTS_EXODUS,
                f"주포({leader.name}) {-streak}일 연속 대량 순매도 (3일 {_fmt_krw_million(-sold)}) "
                f"— 평단가 위협{series.note}",
                f"주포({leader.name}) 순매도 멈춤 여부",
            )
        )

    ret5 = ctx.ret.get(5)
    peak = max([close for _, close in data.prices[:10]] + [ctx.price])
    pullback_text = f"5일 {ret5:+.1f}%" if ret5 is not None else "5일 -"
    if peak > 0:
        pullback_text += f" · 10일 고점 대비 {(ctx.price / peak - 1) * 100:+.1f}%"
    pullback_text += f" → 눌림목 {'맞음' if pullback else '아님'}"
    prog_text = (
        f"프로그램 {_short_date(prog.dt)} {_fmt_krw_million(prog.net_amt)}" if prog_today else "당일 프로그램 데이터 없음"
    )
    lend_text = f"대차 {_short_date(lend.dt)} {_fmt_shares(lend.change)}" if lend else "대차 데이터 없음"
    if sold:
        exodus_detail = (
            f"    {-streak}일 연속 순매도, 3일 {_fmt_krw_million(-sold)}"
            + (f" = 평균 거래대금 {sold_days:.2f}일치" if sold_days is not None else "")
            + f" · 60일 누적의 {share * 100:.1f}% (대량 기준 0.3일치 또는 10%)"
        )
    else:
        exodus_detail = f"    최근 연속 순매도 {max(-streak, 0)}일 (3일 미만)"
    lines += [
        "[채점 근거] ● 적용 / ○ 미적용",
        _rule(broken, _PTS_BREAK, "평단가 -3% 이하 이탈"),
        _rule(in_band and pullback, _PTS_PULLBACK, f"평단가 +1~+3% & 눌림목 ({pullback_text})"),
        _rule(in_band and not pullback, _PTS_ABOVE, "평단가 +1~+3%, 눌림목 아님"),
        _rule(touch, _PTS_TOUCH, "평단가 0~+1% 지지선 터치"),
        _rule(rebound, _PTS_REBOUND, f"평단가 ±3% 부근 & 프로그램 순매수 또는 대차 감소{'' if near else ' — 부근 아님'}"),
        f"    {prog_text} · {lend_text}",
        _rule(exodus, _PTS_EXODUS, "주포 3일↑ 연속 대량 순매도 & 현재가 ≤ 평단가 +5%"),
        exodus_detail + series.note,
        strength_line,
    ]
    factors = _scale_by_strength(factors, conf)
    if leader.transition:
        factors = _cap_transition(factors)
    try:
        from trading.smart_money_tracker import _load_cfg

        sm_cfg = _load_cfg()
    except Exception:
        sm_cfg = {}
    if sm_cfg.get("score_adjust_enabled"):
        if getattr(leader, "dual_buy", False):
            bonus = int(round(float(sm_cfg.get("dual_buy_bonus_pts", 2.0))))
            if bonus:
                factors.append(Factor("leader", bonus, "쌍끌이 수급"))
        if getattr(leader, "handoff", False):
            relief = int(round(float(sm_cfg.get("handoff_relief_pts", 1.0))))
            if relief:
                factors.append(Factor("leader", relief, f"손바뀜 흡수({leader.handoff_to})"))
    oppose_lines, oppose = _oppose(ctx, leader, sum(f.points for f in factors))
    lines += oppose_lines
    if oppose:
        factors.append(oppose)
    total = sum(f.points for f in factors)
    lines.append(f"  합계 {total:+d}점")
    recent = _recent_line(series, "주포")
    if recent:
        lines.append(recent)

    rules = [
        (broken, "평단가 이탈", _PTS_BREAK),
        (in_band and pullback, "지지선 근접 눌림목", _PTS_PULLBACK),
        (in_band and not pullback, "지지선 위 안착", _PTS_ABOVE),
        (touch, "지지선 터치", _PTS_TOUCH),
        (rebound, "반등 신호", _PTS_REBOUND),
        (exodus, f"{leader.name} 연속 대량 순매도", _PTS_EXODUS),
    ]
    applied = " + ".join(f"{label}({points:+d})" for hit, label, points in rules if hit)
    if applied and conf < 1:
        applied = f"[{applied}] × 강도 {conf:.2f}"
    if applied and leader.transition:
        applied = f"{applied} (이탈·교체 진행 중 → 가산점 ×{_TRANSITION_CAP:g})"
    if oppose:
        applied = " + ".join(filter(None, [applied, f"반대 주체 순매도 우세({oppose.points:+d})"]))
    verdict = f"평단가 대비 {gap:+.1f}% · {_band_name(gap)}"
    verdict += f" → {applied} = {total:+d}점" if applied else " → 적용 기준 없음 = 0점"
    summary = (
        f"{leader.days}일 {leader.name} 평단 {avg:,.0f}원 · 현재 {gap:+.1f}% "
        f"(주포점수: {total:+d}점/{_band_short(gap)}{'·이탈·교체' if leader.transition else ''})"
        + (" [VWAP 보정완료]" if leader.vwap else "")
    )
    return Section("leader", lines, summary, rows=[("판정", verdict)]), factors


def _section_smart(data: FlowData, ctx: _Context) -> tuple[Section, list[Factor]]:
    days = data.investor
    if not days:
        return _missing("smart", "ka10059"), []
    foreign, institution = ctx.foreign, ctx.institution
    if not foreign.values or not institution.values:
        return _missing("smart", "ka10059"), []
    f0, i0 = foreign.values[0], institution.values[0]

    factors: list[Factor] = []
    if foreign.latest_label == institution.latest_label:
        day = foreign.latest_label
        both = f"(외인 {_fmt_krw_million(f0)}, 기관 {_fmt_krw_million(i0)})"
    else:
        day = "최근일"
        both = f"(외인 {_amount_tag(foreign)}, 기관 {_amount_tag(institution)})"
    if f0 > 0 and i0 > 0:
        factors.append(Factor("smart", 12, f"외인·기관 {day} 양매수 {both}"))
    elif f0 < 0 and i0 < 0:
        factors.append(Factor("smart", -12, f"외인·기관 {day} 양매도 {both}", "외인·기관 동반 매도 멈춤"))
    else:
        for name, series in (("외인", foreign), ("기관", institution)):
            value = series.values[0]
            text = f"{name} {series.latest_label} 순{'매수' if value > 0 else '매도'} {_fmt_krw_million(value)}"
            if value > 0:
                factors.append(Factor("smart", 4, text))
            elif value < 0:
                factors.append(Factor("smart", -4, text, f"{name} 순매수 전환 여부"))
    for name, series in (("외인", foreign), ("기관", institution)):
        streak = _streak(series.values)
        if streak >= _STREAK_DAYS:
            factors.append(Factor("smart", 3, f"{name} {streak}일 연속 순매수{series.note}"))
        elif streak <= -_STREAK_DAYS:
            factors.append(
                Factor("smart", -3, f"{name} {-streak}일 연속 순매도{series.note}", f"{name} 연속 매도 중단 여부")
            )

    s20 = ctx.smart20_days
    if s20 is not None:
        text = f"20일 외인+기관 순매수 {_fmt_krw_million(ctx.smart20_amt)} (평균 거래대금 {s20:+.2f}일치)"
        if s20 >= 1.0:
            factors.append(Factor("smart", 5, text + " — 대량 매집"))
        elif s20 >= 0.3:
            factors.append(Factor("smart", 3, text))
        elif s20 <= -1.0:
            factors.append(Factor("smart", -5, text + " — 대량 이탈", "20일 누적 순매도 축소 여부"))
        elif s20 <= -0.3:
            factors.append(Factor("smart", -3, text))

    provisional = days[0] if days[0].provisional else None
    confirmed = [d for d in days if not d.provisional]
    basis = f"금일({_short_date(provisional.dt)}) 잠정치 반영" if provisional else "확정치"
    lines = [
        f"외인: {_flow_label(foreign.values)}{foreign.note} / "
        f"기관: {_flow_label(institution.values)}{institution.note}",
        f"{basis} · KRX+NXT 통합",
    ]
    if s20 is not None:
        lines.append(
            f"20일 외인+기관{' (금일 포함)' if provisional else ''} {_fmt_krw_million(ctx.smart20_amt)}"
            f" = 평균 거래대금({_fmt_krw_million(ctx.avg_value20, signed=False)})의 {s20:+.2f}일치"
        )
    summary = f"일별 외인 {_flow_label(foreign.values)} · 기관 {_flow_label(institution.values)}"
    if s20 is not None:
        summary += f" · 20일 누적 {s20:+.2f}일치"
    return (
        Section("smart", lines, summary, rows=_flow_rows(provisional, confirmed), rows_title="(억원 · 순매수)"),
        factors,
    )


def _section_detail(data: FlowData, ctx: _Context) -> tuple[Section, list[Factor]]:
    days = data.investor
    if not days:
        return _missing("detail", "ka10059"), []
    pension = _series(days, "pension").sum(20)
    trust = _series(days, "trust").sum(20)
    private = _series(days, "private_fund").sum(20)
    fin = _series(days, "fin_invest").sum(20)
    individual = _series(days, "individual").sum(20)
    smart = ctx.smart20_amt
    s20 = ctx.smart20_days or 0.0
    ret20 = ctx.ret.get(20)

    factors: list[Factor] = []
    if pension > 0:
        factors.append(Factor("detail", 3, f"연기금 20일 순매수 {_fmt_krw_million(pension)}"))
    elif pension < 0:
        factors.append(Factor("detail", -2, f"연기금 20일 순매도 {_fmt_krw_million(pension)}"))

    if individual > 0 and smart < 0:
        structure = "개인만 순매수 — 외인·기관 물량을 개인이 받는 구조"
        factors.append(Factor("detail", -4, "개인만 순매수 (외인·기관 물량 출회)", "외인·기관 매수 복귀 여부"))
    elif individual < 0 and smart > 0:
        structure = "외인·기관이 개인 물량을 흡수하는 구조"
        factors.append(Factor("detail", 3, "외인·기관이 개인 물량 흡수"))
    elif individual < 0 and smart < 0:
        structure = "개인·외인·기관 모두 순매도 (기타법인 등이 매수)"
    elif individual > 0 and smart > 0:
        structure = "개인·외인·기관 모두 순매수 (기타법인 등이 매도)"
    else:
        structure = "뚜렷한 주체 간 대립 없음"

    divergence = ""
    if ret20 is not None:
        if ret20 <= -3 and s20 >= 0.3:
            divergence = "주가 하락 중 외인·기관 매집 (긍정 다이버전스)"
            factors.append(Factor("detail", 4, f"주가 20일 {ret20:+.1f}% 하락 중 외인·기관 매집"))
        elif ret20 >= 3 and s20 <= -0.3:
            divergence = "주가 상승 중 외인·기관 이탈 (분산 의심)"
            factors.append(
                Factor(
                    "detail",
                    -4,
                    f"주가 20일 {ret20:+.1f}% 상승 중 외인·기관 이탈",
                    "상승 지속 시 외인·기관 매수 동반 여부",
                )
            )

    lines = [
        f"20일 순매수: 연기금 {_fmt_krw_million(pension)} · 투신 {_fmt_krw_million(trust)}",
        f"             사모 {_fmt_krw_million(private)} · 금융투자 {_fmt_krw_million(fin)}",
        f"개인 20일 {_fmt_krw_million(individual)} vs 외인+기관 {_fmt_krw_million(smart)}",
        f"→ {structure}",
    ]
    if ret20 is not None:
        lines.append(f"주가 20일 {ret20:+.1f}%" + (f" → {divergence}" if divergence else " (수급과 뚜렷한 괴리 없음)"))
    if days[0].provisional:
        lines.append("※ 금일 잠정치 포함 (잠정치 0인 주체·개인은 금일 제외)")
    summary = f"20일 연기금 {_fmt_krw_million(pension)} · 개인 {_fmt_krw_million(individual)}"
    if divergence:
        summary += f" · {divergence.split(' (')[0]}"
    return Section("detail", lines, summary), factors


def _section_foreign(data: FlowData, ctx: _Context) -> tuple[Section, list[Factor]]:
    days = data.foreign
    if not days:
        return _missing("foreign", "ka10008"), []
    latest = days[0]
    span = min(20, len(days) - 1)
    base = days[span]
    delta_pp = latest.weight - base.weight
    # 주가 변동에 따른 평가액 변화는 빼고 순수 보유 증감만 보도록 현재가로 환산
    change = (latest.holding - base.holding) * ctx.price / 1_000_000  # 백만원
    change_days = ctx.days_of(change)

    factors: list[Factor] = []
    if change_days is not None:
        text = f"외국인 보유금액 {span}일 {_fmt_krw_million(change)} (평균 거래대금 {change_days:+.2f}일치)"
        if change_days >= 1.0:
            factors.append(Factor("foreign", 4, text))
        elif change_days >= 0.3:
            factors.append(Factor("foreign", 2, text))
        elif change_days <= -1.0:
            factors.append(Factor("foreign", -4, text, "외국인 보유 감소 멈춤"))
        elif change_days <= -0.3:
            factors.append(Factor("foreign", -2, text))
    if latest.exhaustion >= 95:
        factors.append(Factor("foreign", -1, f"외국인 한도소진률 {latest.exhaustion:.1f}% (추가 매수 여력 제한)"))

    held = _fmt_won(latest.holding * ctx.price, signed=False) if ctx.price else "-"
    lines = [
        f"보유금액 {held} (현재가 기준) · 보유비중 {latest.weight:.2f}% · {_short_date(latest.dt)}",
        f"{span}일 변화 {_fmt_krw_million(change)}"
        + (f" (평균 거래대금 {change_days:+.2f}일치)" if change_days is not None else "")
        + f" · 비중 {delta_pp:+.2f}%p",
        f"한도소진률 {latest.exhaustion:.2f}%",
    ]
    summary = f"{span}일 보유 변화 {_fmt_krw_million(change)} · 비중 {latest.weight:.2f}%"
    return Section("foreign", lines, summary), factors


def _section_program(data: FlowData) -> tuple[Section, list[Factor]]:
    days = data.program
    if not days:
        return _missing("program", "ka90013"), []
    latest = days[0]
    amt5 = sum(d.net_amt for d in days[:5])
    amt20 = sum(d.net_amt for d in days[:20])
    streak = _streak([d.net_amt for d in days])
    intraday = " 장중" if _is_intraday(latest.dt) else ""

    factors: list[Factor] = []
    if latest.net_amt > 0:
        factors.append(Factor("program", 4, f"프로그램 최근일{intraday} 순매수 {_fmt_krw_million(latest.net_amt)}"))
    elif latest.net_amt < 0:
        factors.append(Factor("program", -4, f"프로그램 최근일{intraday} 순매도 {_fmt_krw_million(latest.net_amt)}"))
    if amt5 > 0:
        factors.append(Factor("program", 4, f"프로그램 5일 순매수 {_fmt_krw_million(amt5)}"))
    elif amt5 < 0:
        factors.append(Factor("program", -4, f"프로그램 5일 순매도 {_fmt_krw_million(amt5)}", "프로그램 순매수 전환"))
    if amt20 > 0:
        factors.append(Factor("program", 3, f"프로그램 20일 순매수 {_fmt_krw_million(amt20)}"))
    elif amt20 < 0:
        factors.append(Factor("program", -3, f"프로그램 20일 순매도 {_fmt_krw_million(amt20)}"))
    if streak >= _STREAK_DAYS:
        factors.append(Factor("program", 3, f"프로그램 {streak}일 연속 순매수"))
    elif streak <= -_STREAK_DAYS:
        factors.append(Factor("program", -3, f"프로그램 {-streak}일 연속 순매도"))

    side = "매수 우위" if latest.net_amt > 0 else "매도 우위" if latest.net_amt < 0 else "중립"
    traded = sum(d.volume * d.close for d in days[:20]) / 1_000_000
    program_traded = sum((d.buy_amt + d.sell_amt) / 2 for d in days[:20])
    share = program_traded / traded * 100 if traded > 0 else None
    streak_text = (
        f"연속 순{'매수' if streak > 0 else '매도'} {abs(streak)}일" if streak else "연속 흐름 없음"
    )
    lines = [
        f"최근 {_short_date(latest.dt)}{intraday}: {_fmt_krw_million(latest.net_amt)} ({side}) · KRX+NXT 통합",
        f"순매수 금액: 1일 {_fmt_krw_million(latest.net_amt)} · 5일 {_fmt_krw_million(amt5)} · "
        f"20일 {_fmt_krw_million(amt20)}",
        streak_text + (f" · 20일 거래대금 중 프로그램 비중 {share:.0f}%" if share is not None else ""),
    ]
    summary = (
        f"1일{intraday} {_fmt_krw_million(latest.net_amt)}({side}) · 5일 {_fmt_krw_million(amt5)}"
        f" · 20일 {_fmt_krw_million(amt20)}"
    )
    return Section("program", lines, summary), factors


def _short_avg_price(data: FlowData) -> float | None:
    """20일 공매도 수량 가중평균 단가(원). 공매도 수량이 0이면 None."""
    rows = data.short[:20]
    qty = sum(d.short_qty for d in rows)
    if qty <= 0:
        return None
    return sum(d.avg_price * d.short_qty for d in rows) / qty


def _section_short(data: FlowData, ctx: _Context) -> tuple[Section, list[Factor]]:
    days = data.short
    if not days:
        return _missing("short", "ka10014"), []
    latest = days[0]
    w5 = [d.weight for d in days[:5]]
    w20 = [d.weight for d in days[:20]]
    avg5 = sum(w5) / len(w5)
    avg20 = sum(w20) / len(w20)
    ratio = avg5 / avg20 if avg20 > 0 else None

    factors: list[Factor] = []
    weight = latest.weight
    if weight < 1:
        factors.append(Factor("short", 4, f"공매도 비중 {weight:.2f}% (낮음)"))
    elif weight >= 5:
        factors.append(Factor("short", -8, f"공매도 비중 {weight:.2f}% (과열)", "공매도 비중 3% 아래로 하락 여부"))
    elif weight >= 3:
        factors.append(Factor("short", -4, f"공매도 비중 {weight:.2f}% (높음)", "공매도 비중 3% 아래로 하락 여부"))

    surge = ratio is not None and ratio >= 2 and avg5 >= 1
    if surge:
        factors.append(Factor("short", -8, f"공매도 급증 (5일 평균 {avg5:.2f}% = 20일 평균의 {ratio:.1f}배)", "공매도 급증 진정 여부"))
    elif ratio is not None and ratio >= 1.3:
        factors.append(Factor("short", -4, f"공매도 증가 (5일/20일 평균 {ratio:.1f}배)"))
    elif ratio is not None and ratio <= 0.7:
        factors.append(Factor("short", 3, f"공매도 감소 (5일/20일 평균 {ratio:.1f}배)"))

    qty20 = sum(d.short_qty for d in days[:20])
    avg_price = _short_avg_price(data) or 0.0
    gap = _change_pct(ctx.price, avg_price) if avg_price and ctx.price else None
    if gap is not None:
        gap = round(gap, 1)
        if gap < 0:
            factors.append(
                Factor(
                    "short",
                    _PTS_SHORT_UNDER,
                    f"현재가가 20일 공매도 평균단가 {avg_price:,.0f}원 아래 {gap:+.1f}% (공매도 세력 수익 구간)",
                    f"공매도 평균단가 {avg_price:,.0f}원(2차 저항) 돌파 여부",
                )
            )
        elif gap >= _SHORT_BREAKOUT_PCT:
            factors.append(
                Factor(
                    "short",
                    _PTS_SHORT_BREAKOUT,
                    f"현재가가 20일 공매도 평균단가 {avg_price:,.0f}원 상향 돌파 {gap:+.1f}% (숏커버링 기대)",
                )
            )

    if surge:
        state = "급증"
    elif weight >= 5:
        state = "과열"
    elif weight >= 3:
        state = "높음"
    elif weight >= 1:
        state = "보통"
    else:
        state = "안정적"
    vol20 = sum(d.volume for d in days[:20])
    peak = max(days[:20], key=lambda d: d.weight)
    lines = [
        f"최근 {_short_date(latest.dt)} 비중 {weight:.2f}% ({state})",
        f"평균 비중: 5일 {avg5:.2f}% · 20일 {avg20:.2f}%" + (f" (5일/20일 {ratio:.2f}배)" if ratio else ""),
        f"20일 누적 {_fmt_shares(qty20, signed=False)} (거래량의 {qty20 / vol20 * 100:.1f}%)"
        if vol20
        else f"20일 누적 {_fmt_shares(qty20, signed=False)}",
        f"최대 비중일 {_short_date(peak.dt)} {peak.weight:.2f}%",
    ]
    if gap is not None:
        if gap < 0:
            zone = f"공매도 수익 구간 {_PTS_SHORT_UNDER:+d}"
        elif gap >= _SHORT_BREAKOUT_PCT:
            zone = f"상향 돌파 · 숏커버링 기대 {_PTS_SHORT_BREAKOUT:+d}"
        else:
            zone = f"돌파 시험 (0~+{_SHORT_BREAKOUT_PCT:.0f}%) 0"
        lines += [
            f"20일 공매도 평균단가(2차 저항) {avg_price:,.0f}원 vs 현재가 {ctx.price:,}원 ({gap:+.1f}%) → {zone}",
            f"  기준: 아래 {_PTS_SHORT_UNDER:+d} · 0~+{_SHORT_BREAKOUT_PCT:.0f}% 0 · "
            f"+{_SHORT_BREAKOUT_PCT:.0f}% 이상 돌파 {_PTS_SHORT_BREAKOUT:+d}",
        ]
    summary = f"1일 비중 {weight:.2f}%({state}) · 5일/20일 평균 {ratio or 0:.2f}배"
    return Section("short", lines, summary), factors


def _section_lending(data: FlowData) -> tuple[Section, list[Factor]]:
    days = data.lending
    if not days:
        return _missing("lending", "ka20068"), []
    latest = days[0]
    chg5 = _change_pct(latest.balance, days[min(5, len(days) - 1)].balance)
    span = min(20, len(days) - 1)
    chg20 = _change_pct(latest.balance, days[span].balance)
    listed = data.listed_shares
    ratio = latest.balance / listed * 100 if listed else None

    factors: list[Factor] = []
    if chg20 is not None:
        text = f"대차잔고 {span}일 {chg20:+.1f}%"
        if chg20 <= -10:
            factors.append(Factor("lending", 5, text + " 급감 (숏커버·상환)"))
        elif chg20 <= -3:
            factors.append(Factor("lending", 3, text + " 감소"))
        elif chg20 >= 10:
            factors.append(Factor("lending", -5, text + " 급증 (공매도 대기 물량↑)", "대차잔고 증가 멈춤"))
        elif chg20 >= 3:
            factors.append(Factor("lending", -3, text + " 증가"))
    if ratio is not None and ratio >= 5:
        factors.append(Factor("lending", -1, f"대차잔고 상장주식의 {ratio:.1f}% (잠재 공매도 물량 많음)"))

    lines = [
        f"잔고 {_fmt_shares(latest.balance, signed=False)}"
        + (f" (상장주식의 {ratio:.2f}%)" if ratio is not None else "")
        + f" · {_short_date(latest.dt)}",
        "증감: "
        + (f"5일 {chg5:+.1f}%" if chg5 is not None else "5일 -")
        + " · "
        + (f"{span}일 {chg20:+.1f}%" if chg20 is not None else "20일 -"),
        f"최근일 {_fmt_shares(latest.change)} (신규 대차 − 상환)",
    ]
    summary = f"{span}일 잔고 증감 {chg20:+.1f}%" if chg20 is not None else "잔고 증감 -"
    return Section("lending", lines, summary), factors


def _section_credit(data: FlowData, ctx: _Context) -> tuple[Section, list[Factor]]:
    days = data.credit
    if not days:
        return _missing("credit", "ka10013"), []
    latest = days[0]
    span = min(20, len(days) - 1)
    chg20 = _change_pct(latest.balance, days[span].balance)
    rate = latest.balance_rate
    ret20 = ctx.ret.get(20)

    factors: list[Factor] = []
    if rate >= 8:
        factors.append(Factor("credit", -4, f"신용잔고율 {rate:.2f}% (매우 높음, 반대매매 위험)", "신용잔고율 하락 여부"))
    elif rate >= 5:
        factors.append(Factor("credit", -3, f"신용잔고율 {rate:.2f}% (높음)", "신용잔고율 하락 여부"))
    elif rate < 1:
        factors.append(Factor("credit", 2, f"신용잔고율 {rate:.2f}% (낮음, 매물 부담 적음)"))
    if chg20 is not None:
        if chg20 >= 15 and ret20 is not None and ret20 < 0:
            factors.append(Factor("credit", -3, f"주가 하락 중 신용잔고 {span}일 {chg20:+.1f}% 증가 (물타기·반대매매 위험)"))
        elif chg20 >= 25:
            factors.append(Factor("credit", -2, f"신용잔고 {span}일 {chg20:+.1f}% 급증 (개인 레버리지 과열)"))
        elif chg20 <= -15:
            factors.append(Factor("credit", 2, f"신용잔고 {span}일 {chg20:+.1f}% 감소 (매물 정리)"))

    lines = [
        f"잔고율 {rate:.2f}% · 잔고 {_fmt_shares(latest.balance, signed=False)} · {_short_date(latest.dt)}",
        f"{span}일 증감 {chg20:+.1f}% ({span}일 전 {_fmt_shares(days[span].balance, signed=False)})"
        if chg20 is not None
        else "20일 증감 -",
    ]
    summary = f"1일 잔고율 {rate:.2f}%" + (f" · {span}일 잔고 증감 {chg20:+.1f}%" if chg20 is not None else "")
    return Section("credit", lines, summary), factors


# ---------------------------------------------------------------------------
# 종합
# ---------------------------------------------------------------------------


def _conclusion(total: int) -> str:
    if total >= POSITIVE_MIN:
        return "매수 긍정적"
    if total >= NEUTRAL_MIN:
        return "관망"
    return "주의"


def calculate_smart_score(data: FlowData) -> SmartScore:
    ctx = _context(data)
    entity = identify_main_entity(data.investor)
    leader = entity if entity is not None and not entity.is_seller else None
    seller = entity if entity is not None and entity.is_seller else None
    retail = estimate_retail_cost(data.investor)
    built = [
        _section_leader(data, ctx, entity),
        _section_smart(data, ctx),
        _section_detail(data, ctx),
        _section_retail(data, ctx, retail),
        _section_foreign(data, ctx),
        _section_program(data),
        _section_short(data, ctx),
        _section_lending(data),
        _section_credit(data, ctx),
    ]
    sections = [section for section, _ in built]
    factors = [factor for _, items in built for factor in items]
    total = BASE_SCORE + sum(f.points for f in factors)  # 상·하한 없음 (100 초과·0 미만 그대로)
    missing = [TR_LABELS[tr] for tr in TR_LABELS if tr in data.errors]
    gap = _support_gap(leader, ctx.price)
    return SmartScore(
        total=total,
        conclusion=_conclusion(total),
        sections=sections,
        factors=factors,
        missing=missing,
        leader=leader,
        leader_gap=gap,
        leader_distance=_distance_text(gap, _is_pullback(data, ctx)) if gap is not None else "",
        seller=seller,
        retail=retail,
        short_avg=_short_avg_price(data),
        price=ctx.price,
    )


def _verdict(score: SmartScore) -> str:
    """요인 우세 판단 + 점수 계산식 (상·하한 없음)."""
    pos = sum(f.points for f in score.positives)
    neg = -sum(f.points for f in score.negatives)
    if pos > neg * 1.5:
        tone = "긍정 요인 우세"
    elif neg > pos * 1.5:
        tone = "위험 요인 우세"
    else:
        tone = "긍정·위험 요인 혼재"
    raw = BASE_SCORE + pos - neg
    calc = f"기본 {BASE_SCORE} + 가점 {pos} − 감점 {neg} = {raw}"
    calc += f" → {score.total}점" if raw != score.total else "점"
    return f"{tone} ({calc})"


def _factor_line(factor: Factor) -> str:
    return f"{point_icon(factor.points)} {bold(f'{factor.points:+d}')} {esc(factor.text)}"


_ITEM_SEP = " | "  # 항목 설명 안에 '·' '/' 가 쓰여 구분자로 쓰지 않음


def score_formula(score: SmartScore) -> str:
    """'기본 30 + 가점 72 − 감점 2 = 100점' (상·하한 없음 — 총점이 다르게 들어오면 '→ N점' 으로 표시)."""
    pos = sum(f.points for f in score.positives)
    neg = -sum(f.points for f in score.negatives)
    raw = BASE_SCORE + pos - neg
    calc = f"기본 {BASE_SCORE} + 가점 {pos} − 감점 {neg} = {raw}"
    if raw != score.total:
        return f"{calc} → {score.total}점"
    return f"{calc}점"


def score_breakdown_lines(score: SmartScore) -> list[str]:
    """총점 상세 (HTML) — 영역마다 소계 한 줄(* , 펼친 상태) + 그 영역 항목 전부를 한 줄로 이은 접기 인용(-).
    항목은 '무엇 때문인지 → 점수', 항목 사이는 _ITEM_SEP. 영역은 기여가 큰 순(가점 먼저, 감점 나중).
    0점·데이터 없는 영역은 한 줄로 묶는다."""
    lines = [bold("[점수 구성]") + f" {esc(score_formula(score))}"]
    by_area: dict[str, list[Factor]] = {}
    for f in score.factors:
        by_area.setdefault(f.category, []).append(f)
    areas = sorted(by_area.items(), key=lambda kv: -sum(f.points for f in kv[1]))
    for key, factors in areas:
        subtotal = sum(f.points for f in factors)
        kind = "가점" if subtotal > 0 else "감점" if subtotal < 0 else "상쇄"
        lines.append(f"* {bold(_CATEGORY_LABEL.get(key, key))} {point_icon(subtotal)} {bold(f'{subtotal:+d}점')} ({kind})")
        items = sorted(factors, key=lambda f: -f.points if subtotal >= 0 else f.points)
        lines.append(fold(["- " + _ITEM_SEP.join(f"{f.text} → {f.points:+d}" for f in items)]))
    unavailable = {s.key for s in score.sections if not s.available}
    zero = [label for key, label, _ in CATEGORIES if key not in by_area and key not in unavailable]
    missing = [label for key, label, _ in CATEGORIES if key in unavailable]
    if zero:
        lines.append(esc(f"> 가감 없음(0점): {' · '.join(zero)}"))
    if missing:
        lines.append(esc(f"> 데이터 없음(중립 0점): {' · '.join(missing)}"))
    return lines


def supply_area_brief(score: SmartScore) -> str:
    """한 줄 요약: '기본30 · 주포+8 · 외인·기관+9 · 공매도+15 = 72' (이모지 없음)."""
    parts = [f"기본{BASE_SCORE}"]
    for key, label, _icon in CATEGORIES:
        pts = score.points(key)
        if pts:
            parts.append(f"{label}{pts:+d}")
    if score.raw != score.total:
        return " · ".join(parts) + f" = {score.raw} → {score.total}점"
    return " · ".join(parts) + f" = {score.total}점"


def supply_detail_rows(score: SmartScore, *, max_factors: int = 3) -> list[str]:
    """영역별 근거 (이모지 없음). 헤더에 계산식 1회만."""
    rows = [f"수급 {_verdict(score)}"]
    for key, label, _icon in CATEGORIES:
        section = next((s for s in score.sections if s.key == key), None)
        factors = [f for f in score.factors if f.category == key]
        pts = score.points(key)
        if section is None and not factors:
            continue
        if section is not None and not section.available:
            rows.append(f"- {label} 0 — 데이터 없음(중립)")
            continue
        summary = section.summary if section else ""
        head = f"- {label} {pts:+d}"
        if summary:
            head += f" — {summary}"
        rows.append(head)
        ranked = sorted(factors, key=lambda f: (-abs(f.points), -f.points))
        for f in ranked[:max_factors]:
            rows.append(f"  {f.points:+d} {f.text}")
    if score.missing:
        rows.append(f"* 미조회(중립 0): {', '.join(score.missing)}")
    watch = support_watch(score)
    if watch:
        rows.append(f"* 체크: {watch}")
    return rows


def _price_html(ctx: _Context) -> str:
    price = bold(f"{ctx.price:,}원") if ctx.price else "-"
    rets = " · ".join(f"{n}일 {ctx.ret[n]:+.1f}%" for n in (5, 20, 60) if n in ctx.ret)
    return f"현재가 {price}" + (f" · {esc(rets)}" if rets else "")


def _fusion_head(data: FlowData, score: SmartScore, news: NewsScore) -> str:
    """news 옵션 리포트 머리: 수급 점수 + AI 뉴스 점수 합성 (치명적 악재면 0점)."""
    total = combine_total(score.total, news)
    if news.is_critical_risk:
        calc, verdict = f"치명적 악재로 0점 차단 · 수급 {score.total}점", "매수 금지"
    else:
        calc, verdict = f"수급 {score.total}점 + 뉴스 {news.news_score:+d}점 적용", _conclusion(total)
    return "\n".join([
        "====================", bold(f"[1] [{data.label}] AI 융합 심층 분석 리포트"), "====================",
        f"{level_icon(total)} 종합 점수: {bold(f'{total}점 / 100점 · {verdict}')} ({esc(calc)})",
    ])


def report_blocks(data: FlowData, score: SmartScore, news: NewsScore | None = None) -> list[str]:
    """텔레그램 HTML 리포트 블록 목록 (블록 단위로 메시지에 묶어 보냄).
    news 가 있으면 맨 앞에 합성 종합 점수 + [AI 뉴스·공시 심층 분석] 패널을 붙인다."""
    blocks = _flow_report_blocks(data, score)
    if news is None:
        return blocks
    return [_fusion_head(data, score, news), news_panel_html(news), bold("[기존 수급·공매도 분석]")] + blocks


def _flow_report_blocks(data: FlowData, score: SmartScore) -> list[str]:
    ctx = _context(data)
    available = len(TR_LABELS) - len(score.missing)
    head = [
        "====================", bold(f"[1] {data.label} 수급·공매도 심층 분석"), "====================",
        _price_html(ctx),
        "",
        f"{level_icon(score.total)} 종합 {bold(f'{score.total}점 · {score.conclusion}')}",
        italic(f"{_verdict(score)} · 데이터 {available}/{len(TR_LABELS)} TR"),
    ]
    if score.missing:
        head.append(f"[ERR] 조회 실패: {esc(', '.join(score.missing))} — 해당 영역 중립(0점)")
    head += ["", *key_point_html(score)]
    blocks = ["\n".join(head)]

    breakdown = [bold(f"[영역별 점수] (기본 {BASE_SCORE})")]
    for section in score.sections:
        pts = score.points(section.key) if section.available else 0
        breakdown.append(f"{point_icon(pts)} {esc(section.title)} {bold(f'{pts:+d}')} · {esc(section.summary)}")
    blocks.append("\n".join(breakdown))

    factors: list[str] = []
    if score.positives:
        factors.append(bold("[긍정 요인]"))
        factors += [_factor_line(f) for f in score.positives[:_TOP_FACTORS]]
    if score.negatives:
        if factors:
            factors.append("")
        factors.append(bold("[위험 요인]"))
        factors += [_factor_line(f) for f in score.negatives[:_TOP_FACTORS]]
    support = support_watch(score)
    watches = list(dict.fromkeys(([support] if support else []) + [f.watch for f in score.negatives if f.watch]))
    if watches:
        factors += ["", bold("[체크포인트]")] + [f"- {esc(w)}" for w in watches[:_MAX_WATCH]]
    factors += [
        "",
        f"{level_icon(score.total)} 결론: {bold(f'{score.total}점 · {score.conclusion}')} — {esc(_verdict(score))}",
    ]
    blocks.append("\n".join(factors))

    blocks.append(bold("[영역별 상세]") + " — 인용 블록을 누르면 펼쳐집니다")
    for section in score.sections:
        pts = score.points(section.key) if section.available else 0
        parts = [bold(f"[{section.title}] ({pts:+d}점)")]
        if section.rows_title:
            parts.append(esc(section.rows_title))
        parts += [f"- {bold(label)} {esc(text)}" for label, text in section.rows]
        parts.append(fold(section.lines))
        blocks.append("\n".join(parts))
    return blocks


def support_watch(score: SmartScore) -> str:
    seller = score.seller
    if score.downtrend and seller is not None and seller.resistance:
        return f"하방 주포({seller.name}) 평단 {seller.resistance:,.0f}원(1차 저항) 돌파 여부"
    leader, gap = score.leader, score.leader_gap
    if leader is None or leader.avg_price is None or gap is None:
        return ""
    avg = leader.avg_price
    if gap <= _BREAK_PCT:
        return f"주포 평단가 {avg:,.0f}원 회복 여부"
    return f"주포({leader.name}) 평단가 {avg:,.0f}원 −3%({avg * 0.97:,.0f}원) 이탈 여부"


def _resistance_key_points(score: SmartScore) -> list[str]:
    """하락·매도 추세 핵심 타점: 1차(하방 주포)·2차(공매도) 저항과 개인 악성 매물."""
    seller = score.seller
    price = score.price
    span = f"{seller.days}일" if seller.adjusted else f"{LOOKBACK_DAYS}일"
    lines = [
        bold("[핵심 타점 (저항선 및 매물대)]"),
        bold(f"{span} 주도 매수 주체 없음") + " "
        + (f"(하방 압력 {score.points('leader'):+d}점)" if score.points("leader") else "(순매도 규모 미미 · 중립)"),
    ]
    if seller.resistance:
        lines.append(
            f"- 1차 저항 (하방 주포): {esc(seller.name)} 평단가 {bold(f'{seller.resistance:,.0f}원')}"
            f" ({esc(_above_text(seller.resistance, price))})"
        )
    else:
        lines.append(f"- 1차 저항 (하방 주포): {esc(seller.name)} 평단가 산출 불가")
    if score.short_avg:
        lines.append(
            f"- 2차 저항 (공매도): 공매도 평단가 {bold(f'{score.short_avg:,.0f}원')}"
            f" ({esc(_above_text(score.short_avg, price))})"
        )
    else:
        lines.append("- 2차 저항 (공매도): 공매도 데이터 없음")
    retail = score.retail
    if retail is not None and price:
        gap = (price / retail.avg_price - 1) * 100
        state = f"현재가 대비 {gap:+.1f}% 손실중" if gap < 0 else f"현재가 대비 {gap:+.1f}% 수익 구간"
        lines.append(
            f"- 악성 매물 (개인): 개인 {retail.days}일 평단가 {bold(f'{retail.avg_price:,.0f}원')} ({under(state)})"
        )
    else:
        section = next((s for s in score.sections if s.key == "retail"), None)
        lines.append(f"- 악성 매물 (개인): 해당 없음 ({esc(section.summary if section else '산출 불가')})")
    return lines


def key_point_html(score: SmartScore) -> list[str]:
    """핵심 타점 (HTML). 상승·매집 추세는 주포 지지선, 하락·매도 추세는 저항선·매물대."""
    if score.downtrend:
        return _resistance_key_points(score)
    leader = score.leader
    lines = [bold("[핵심 타점 (주포 지지선)]")]
    if leader is None:
        section = next((s for s in score.sections if s.key == "leader"), None)
        reason = section.summary if section else "주포 없음"
        return lines + [f"- 주포: {esc(reason)}"]
    span = f"{leader.days}일" if leader.adjusted else f"{LOOKBACK_DAYS}일"
    lines.append(f"- 주포: {bold(leader.name)} ({span}, 누적 {esc(_fmt_krw_million(leader.net_amt))})")
    if leader.avg_price is None or score.leader_gap is None:
        return lines + [f"- 추정 평단가: 산출 불가 ({esc(leader.method)})"]
    lines.append(f"- 추정 평단가: {bold(f'{leader.avg_price:,.0f}원')}")
    lines.append(f"{point_icon(score.points('leader'))} 현재가와의 거리: {under(score.leader_distance)}")
    return lines


def format_compact(data: FlowData, score: SmartScore, rank: int | None = None) -> str:
    """관심종목 일괄 분석용 요약 (HTML). 영역별 점수는 접기 인용."""
    prefix = f"{rank}. " if rank is not None else ""
    lines = [f"{level_icon(score.total)} {bold(f'{prefix}{data.label} {score.total}점 · {score.conclusion}')}"]
    leader = next((s for s in score.sections if s.key == "leader"), None)
    if leader is not None:
        lines.append(f"- 주포: {esc(leader.summary)}")
    if score.positives:
        lines.append(_factor_line(score.positives[0]))
    if score.negatives:
        lines.append(_factor_line(score.negatives[0]))
    lines.append(
        fold([f"{s.title} {score.points(s.key):+d}: {s.summary}" for s in score.sections])
    )
    return "\n".join(lines)


def pool_blocks(
    results: list[tuple[FlowData, SmartScore]],
    failed: list[str],
    *,
    skipped: int = 0,
) -> list[str]:
    ranked = sorted(results, key=lambda item: item[1].total, reverse=True)
    lines = ["====================", bold(f"[1] 관심종목 수급·공매도 심층 분석 ({len(ranked)}종목, 점수순)"), "===================="]
    for idx, (data, score) in enumerate(ranked, 1):
        lines.append(f"{level_icon(score.total)} {idx}. {esc(data.label)} {bold(f'{score.total}점')} · {esc(score.conclusion)}")
    if failed:
        lines.append(f"[ERR] 데이터를 불러올 수 없음: {esc(', '.join(failed))}")
    if skipped:
        lines.append(f"* 최대 종목 수 초과로 {skipped}종목 제외")
    lines.append(italic("상세: analyze {종목} 으로 개별 리포트 확인"))
    return ["\n".join(lines)] + [
        format_compact(data, score, idx) for idx, (data, score) in enumerate(ranked, 1)
    ]


def ai_digest(score: SmartScore) -> str:
    """recm AI 프롬프트용 한 줄 요약."""
    parts = ", ".join(f"{label} {score.points(key):+d}" for key, label, _ in CATEGORIES)
    pos = "; ".join(f.text for f in score.positives[:2]) or "없음"
    neg = "; ".join(f.text for f in score.negatives[:2]) or "없음"
    leader = next((s.summary for s in score.sections if s.key == "leader"), "")
    return (
        f"심층 {score.total}점({score.conclusion}) [{parts}] 주포: {leader or '-'} / 긍정: {pos} / 위험: {neg}"
    )
