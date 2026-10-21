"""매매 복기 (복기 [일수]) — 체결 기록 · 주문 근거 · 추천 성과를 한 리포트로.

  [1] 매매 복기     : 체결 CSV(logs/YYYYMMDD_{모드}.csv)를 종목별 선입선출(FIFO)로 매수 → 매도를 짝지어
                     청산 건마다 진입·청산 가격, 손익, 보유 기간, 진입 전략·근거, 청산 사유를 만든다.
                     승률 · 손익비(평균 수익 ÷ 평균 손실) · Profit Factor(총수익 ÷ 총손실) · 전략별 · 청산 사유별 · 베스트/워스트.
                     손익은 체결가 기준(수수료·세금 제외) — 계좌 실현손익은 일일 리포트(ka10074) 참고.
  [3] 추천·판단 성과 : signal_log(recmtotal · auto buy · watch · 타사 계좌 분석) 의 5·10·20거래일 수익률을
                     종합 점수 구간별 · 출처별 · 대응 액션별로 집계 (액션 적중 = 매도 계열은 이후 하락, 보유 계열은 이후 상승).
                     + 매수·매도 판단(주문 / 점수 미달 스킵 / 필터 스킵 / 보류) 사후 검증과 놓친 상승·하락 TOP N
  [4] 타사 계좌 추이 : watch real 스냅샷(real_eval) 계좌별 비중 가중 수익률 추이 · 보유 종목 이후 수익률 · 최대 손실
  근거 연결       : trade_journal(주문 근거) 에서 같은 종목코드·구분의 직전 기록(같은 날)을 진입·청산 근거로 붙인다.
                     진입 근거의 종합 점수 구성(수급·차트·섹터·시황·유동성·재료)은 청산 건의 entry_scores 로 이어진다.
  종목코드        : 체결 CSV 의 종목코드 열 → 없으면(예전 형식) 같은 이름의 다른 체결·주문 근거에서 코드를 찾고,
                     그래도 없으면 UNKNOWN_CODE 로 두고 종목명끼리 짝짓는다 (누락 없이 복기, 근거 연결만 이름 기준).
  [전략별 성과 분석] : 진입 종합 점수 구간별 승률·수익률·손익비 + 구성 항목 점수와 청산 수익률의 상관계수(기여도).
  [주포 수급 복기] : 청산 건마다 ka10059 일별 수급으로 smart_money_tracker 주포를 재구성 (attach_smart_money).
                     주포평단괴리 = 진입가 ÷ 진입 전날까지 60거래일 주포 평단가(순매수일 VWAP) − 1 (체결 시점에 알 수 있던 값만)
                     보유중수급   = 진입일~청산일 주포 순매수 수량 누적 → 유지(≥0) / 감소 / 이탈(순매도 ≥ 진입 전 누적 × 30%)
  진입을 찾으려고 복기 기간보다 ENTRY_LOOKBACK_DAYS 일 앞의 체결까지 읽는다.
"""

from __future__ import annotations

import csv
import re
import statistics
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from utils.formatters import to_float

if TYPE_CHECKING:
    from trading.kiwoom_tr_manager import InvestorDay

ENTRY_LOOKBACK_DAYS = 180
TOP_N = 3
SCORE_BUCKETS = ((70, 101, "70점 이상"), (60, 70, "60~69점"), (0, 60, "60점 미만"))
TRIP_SCORE_BUCKETS = ((80, 101, "80+"), (60, 80, "60~79"), (0, 60, "60 미만"))
MIN_CORR_SAMPLES = 3
UNKNOWN_CODE = "Unknown"
SELL_ACTIONS = ("전량 손절", "전량 익절", "비중 축소")  # 부분 매도는 '부분 매도 50%' 처럼 비율이 붙어 접두로 판별
_TOTAL_IN_REASON = re.compile(r"종합 (\d+)점")
SMART_MONEY_MAX_CODES = 20  # 복기 1회에 주포 수급을 조회할 최대 종목 수 (최근 청산 종목 우선, 종목당 ka10059 금액·수량)
SMART_MONEY_ROW_MARGIN = 5  # 평일 수로 어림한 필요 거래일에 더하는 여유분
FLOW_KEEP, FLOW_DECREASE, FLOW_EXIT = "유지", "감소", "이탈"
FLOW_ORDER = (FLOW_KEEP, FLOW_DECREASE, FLOW_EXIT)


@dataclass
class Fill:
    time: datetime
    name: str
    side: str  # 매수 / 매도
    price: int
    qty: int
    strategy: str
    code: str = ""  # 체결 CSV 종목코드 (예전 형식은 빈 값)


@dataclass
class _Lot:
    time: datetime
    price: int
    qty: int
    strategy: str
    reason: str
    scores: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class SmartMoneyCheck:
    """청산 건 하나의 주포 수급 복기 (smart_money_tracker 기준)."""

    entity: str  # 주포 이름 (외국인 / 기관 / 기관(진성))
    side: str  # buy = 매수 주포, sell = 하방 주포(순매도 우위)
    avg_price: float | None  # 진입 전날까지 60거래일 평단가 (하방 주포는 순매도일 VWAP 저항선)
    method: str
    entry_net_qty: int  # 진입 전 60거래일 누적 순매수 수량(주)
    hold_net_qty: int | None  # 진입일~청산일 누적 순매수 수량(주), 수량 데이터가 없으면 None
    hold_low_qty: int | None  # 보유 중 누적 순매수 수량의 최저점(주)
    hold_days: int  # 보유 기간 거래일 수 (진입일·청산일 포함)
    flow: str  # FLOW_KEEP / FLOW_DECREASE / FLOW_EXIT, 판정 불가·하방 주포면 ""

    @property
    def is_seller(self) -> bool:
        from trading.smart_money_tracker import SIDE_SELL

        return self.side == SIDE_SELL


@dataclass
class RoundTrip:
    name: str
    qty: int
    entry_time: datetime
    entry_price: float  # 짝지은 매수분 가중평균
    exit_time: datetime
    exit_price: int
    entry_strategy: str
    exit_strategy: str
    entry_reason: str = ""
    exit_reason: str = ""
    code: str = ""  # 종목코드 · 확인 못 하면 UNKNOWN_CODE
    entry_scores: dict[str, float] = field(default_factory=dict)  # 진입 근거의 {종합, 수급, 차트, …}
    smart: SmartMoneyCheck | None = None  # attach_smart_money 로 채움

    @property
    def main_gap_pct(self) -> float | None:
        """[주포평단괴리] 진입가 ÷ 주포 평단가 − 1 (%). 양수 = 주포보다 비싸게 진입."""
        avg = self.smart.avg_price if self.smart else None
        return (self.entry_price / avg - 1) * 100 if avg else None

    @property
    def pnl(self) -> float:
        return (self.exit_price - self.entry_price) * self.qty

    @property
    def pnl_pct(self) -> float:
        return (self.exit_price / self.entry_price - 1) * 100 if self.entry_price else 0.0

    @property
    def hold_days(self) -> float:
        return (self.exit_time - self.entry_time).total_seconds() / 86400

    @property
    def exit_category(self) -> str:
        """청산 사유 분류 — 자동 청산은 세부 사유(손절가 이탈·1차 익절 등), 나머지는 전략 이름."""
        from trading.trade_journal import strategy_label

        if self.exit_strategy == "auto_stop" and self.exit_reason:
            return f"자동 청산 · {self.exit_reason.split(' · ')[0]}"
        return strategy_label(self.exit_strategy)


@dataclass
class TradeReview:
    start: date
    end: date
    mode_tag: str
    trips: list[RoundTrip] = field(default_factory=list)  # 기간 안에 청산된 건
    open_names: dict[str, int] = field(default_factory=dict)  # 미청산 수량
    unmatched_sells: int = 0  # 진입 기록을 못 찾은 매도 (복기 기간 이전 매수 등)
    bad_rows: int = 0  # 가격 0 등 읽을 수 없는 체결 행
    weekend_rows: int = 0  # 주말 날짜 체결 행 (휴장일 동기화가 직전 거래일 체결을 중복 기록한 것)
    unknown_codes: int = 0  # 종목코드를 확인 못 해 종목명으로 짝지은 청산 건
    smart_checked: bool = False  # attach_smart_money 실행 여부 (로그인 전 복기는 False)


# ---------------------------------------------------------------------------
# 체결 읽기 · FIFO 짝짓기
# ---------------------------------------------------------------------------


def load_fills(start: date, end: date, mode_tag: str) -> tuple[list[Fill], int, int]:
    """기간 [start, end] 체결 CSV (현재 모드) → 시간순 Fill, 읽지 못한 행 수, 주말 파일 행 수.
    주말(휴장일) 파일은 장마감 동기화가 직전 거래일 체결을 다시 적은 중복이라 읽지 않는다."""
    from utils.trade_log_paths import log_csv_path

    fills, bad, weekend = [], 0, 0
    day = start
    while day <= end:
        path: Path = log_csv_path(f"{day:%Y%m%d}", "real" if mode_tag == "real" else "paper")
        is_weekend = day.weekday() >= 5
        day += timedelta(days=1)
        if not path.is_file():
            continue
        if is_weekend:
            with path.open(encoding="utf-8-sig", newline="") as f:
                weekend += sum(1 for row in csv.DictReader(f) if str(row.get("체결시간") or "")[:1].isdigit())
            continue
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                when = str(row.get("체결시간") or "")
                if not when or when.startswith("#"):
                    continue
                try:
                    fill = Fill(
                        datetime.strptime(when, "%Y-%m-%d %H:%M:%S"),
                        str(row.get("종목명") or "").strip(),
                        str(row.get("매수매도") or "").strip(),
                        int(float(str(row.get("가격") or 0).replace(",", ""))),
                        int(float(str(row.get("수량") or 0).replace(",", ""))),
                        str(row.get("전략") or "").strip() or "미상",
                        _code(row.get("종목코드")),
                    )
                except ValueError:
                    bad += 1
                    continue
                if fill.price <= 0 or fill.qty <= 0 or fill.side not in ("매수", "매도") or not fill.name:
                    bad += 1
                    continue
                fills.append(fill)
    fills.sort(key=lambda f: f.time)
    return fills, bad, weekend


def _code(raw) -> str:
    """종목코드 6자리 정규화 (A005930 → 005930). 비었거나 6자리가 아니면 빈 값."""
    value = str(raw or "").strip()
    if len(value) == 7 and value[0].isalpha():
        value = value[1:]
    if value.isdigit():
        value = value.zfill(6)
    return value if len(value) == 6 else ""


def journal_scores(row: dict) -> dict[str, float]:
    """주문 근거 행 → {종합, 수급, 차트, …}. 점수 칸이 생기기 전 기록은 사유의 '종합 N점'만 쓴다."""
    from trading.trade_journal import SCORE_FIELDS, TOTAL_FIELD

    scores = {k: v for k in (TOTAL_FIELD, *SCORE_FIELDS) if (v := to_float(row.get(k), None)) is not None}
    if TOTAL_FIELD not in scores:
        m = _TOTAL_IN_REASON.search(str(row.get("사유") or ""))
        if m:
            scores[TOTAL_FIELD] = float(m.group(1))
    return scores


@dataclass
class _JournalHit:
    when: datetime
    strategy: str
    reason: str
    scores: dict[str, float]


@dataclass
class _JournalIndex:
    by_code: dict[tuple[str, str], list[_JournalHit]] = field(default_factory=lambda: defaultdict(list))
    by_name: dict[tuple[str, str], list[_JournalHit]] = field(default_factory=lambda: defaultdict(list))
    name_to_code: dict[str, str] = field(default_factory=dict)


def _journal_index(journal: list[dict], mode_tag: str) -> _JournalIndex:
    """(종목코드|종목명, buy|sell) → 시간순 주문 근거. 이름 → 코드 매핑도 함께 (예전 체결 CSV 코드 보완)."""
    index = _JournalIndex()
    for row in journal:
        if row.get("모드") and row["모드"] != mode_tag:
            continue
        try:
            when = datetime.strptime(str(row.get("일시")), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        hit = _JournalHit(when, str(row.get("전략") or ""), str(row.get("사유") or ""), journal_scores(row))
        side = str(row.get("구분") or "")
        code, name = _code(row.get("코드")), str(row.get("종목명") or "").strip()
        if code:
            index.by_code[(code, side)].append(hit)
        if name:
            index.by_name[(name, side)].append(hit)
            if code:
                index.name_to_code[name] = code
    for rows in (*index.by_code.values(), *index.by_name.values()):
        rows.sort(key=lambda h: h.when)
    return index


def _journal_for(index: _JournalIndex, code: str, name: str, side: str, when: datetime) -> _JournalHit | None:
    """같은 종목(코드 우선, 모르면 이름)·구분·같은 날, 체결 시각 이전의 가장 가까운 주문 근거."""
    rows = index.by_code.get((code, side)) if code and code != UNKNOWN_CODE else index.by_name.get((name, side))
    best = None
    for hit in rows or []:
        if hit.when > when:
            break
        if hit.when.date() == when.date():
            best = hit
    return best


def resolve_codes(fills: list[Fill], index: _JournalIndex) -> dict[str, str]:
    """종목명 → 종목코드. 코드가 있는 체결 행 우선, 다음 주문 근거. 못 찾은 이름은 빠진다."""
    mapping = dict(index.name_to_code)
    for f in fills:
        if f.code:
            mapping[f.name] = f.code
    return mapping


def build_round_trips(fills: list[Fill], journal: list[dict], mode_tag: str, since: date) -> TradeReview:
    """종목코드 기준 FIFO 짝짓기. since 이후 청산된 건만 trips 에 담는다 (그 이전 체결은 진입 lot 재구성용).
    코드를 확인 못 한 종목(예전 CSV · 근거 기록 없음)은 'Unknown:종목명' 키로 이름끼리 짝짓고 code=UNKNOWN_CODE."""
    index = _journal_index(journal, mode_tag)
    codes = resolve_codes(fills, index)
    lots: dict[str, deque[_Lot]] = defaultdict(deque)
    names: dict[str, str] = {}
    review = TradeReview(since, since, mode_tag)
    for f in fills:
        code = f.code or codes.get(f.name, "")
        key = code or f"{UNKNOWN_CODE}:{f.name}"
        code = code or UNKNOWN_CODE
        names[key] = f.name
        if f.side == "매수":
            hit = _journal_for(index, code, f.name, "buy", f.time)
            lots[key].append(
                _Lot(f.time, f.price, f.qty, f.strategy, hit.reason if hit else "", hit.scores if hit else {})
            )
            continue
        remaining, matched, cost = f.qty, [], 0.0
        queue = lots[key]
        while remaining and queue:
            lot = queue[0]
            take = min(lot.qty, remaining)
            matched.append((lot, take))
            cost += lot.price * take
            lot.qty -= take
            remaining -= take
            if lot.qty == 0:
                queue.popleft()
        if f.time.date() < since:
            continue
        if remaining:
            review.unmatched_sells += 1
        if not matched:
            continue
        qty = f.qty - remaining
        first = matched[0][0]
        exit_hit = _journal_for(index, code, f.name, "sell", f.time)
        review.trips.append(
            RoundTrip(
                f.name, qty, first.time, cost / qty, f.time, f.price, first.strategy, f.strategy,
                first.reason, exit_hit.reason if exit_hit else "", code, dict(first.scores),
            )
        )
        if code == UNKNOWN_CODE:
            review.unknown_codes += 1
    review.open_names = {
        names[key]: sum(l.qty for l in q) for key, q in lots.items() if sum(l.qty for l in q) > 0
    }
    return review


def review_trades(days: int, mode_tag: str | None = None, journal: list[dict] | None = None) -> TradeReview:
    from trading.trade_journal import load_journal
    from utils.trade_log_paths import mode_file_tag

    mode_tag = mode_tag or mode_file_tag()
    end = date.today()
    start = end - timedelta(days=days - 1)
    fills, bad, weekend = load_fills(start - timedelta(days=ENTRY_LOOKBACK_DAYS), end, mode_tag)
    review = build_round_trips(fills, journal if journal is not None else load_journal(), mode_tag, start)
    review.end, review.bad_rows, review.weekend_rows = end, bad, weekend
    return review


# ---------------------------------------------------------------------------
# 주포 수급 복기 (smart_money_tracker)
# ---------------------------------------------------------------------------


def hold_flow(entry_net_qty: int, hold_net_qty: int | None) -> str:
    """[보유중수급] 보유 기간 주포 순매수 수량 → 유지(≥0) · 감소(순매도 < 진입 전 누적 × TRANSITION_SHARE) · 이탈.
    수량 데이터가 없거나 진입 전 누적이 0 이하면 ''."""
    from trading.smart_money_tracker import TRANSITION_SHARE

    if hold_net_qty is None or entry_net_qty <= 0:
        return ""
    if hold_net_qty >= 0:
        return FLOW_KEEP
    return FLOW_EXIT if -hold_net_qty >= entry_net_qty * TRANSITION_SHARE else FLOW_DECREASE


def smart_money_check(days: list[InvestorDay], entry: datetime, exit_time: datetime) -> SmartMoneyCheck | None:
    """일별 수급(순서 무관) → 진입 시점 주포·평단가 + 보유 기간 주포 순매수 누적.
    주포는 진입일 전날까지(체결 시점에 확정된 값)로만 판정해 미래 정보를 섞지 않는다.
    주포를 정할 수 없으면(가용 거래일 MIN_DAYS 미만 · 양쪽 순매수 0) None."""
    from trading import smart_money_tracker as smt

    entry_key, exit_key = f"{entry:%Y%m%d}", f"{exit_time:%Y%m%d}"
    ordered = sorted(days, key=lambda d: d.dt, reverse=True)
    main = smt.identify_main_entity([d for d in ordered if d.dt < entry_key])
    if main is None:
        return None
    hold = [d for d in reversed(ordered) if entry_key <= d.dt <= exit_key]
    flows = [smt.quantity(d, main.key) for d in hold]
    hold_qty = low = None
    if hold and (main.net_qty or any(flows)):
        running, low = 0, 0
        for q in flows:
            running += q
            low = min(low, running)
        hold_qty = running
    return SmartMoneyCheck(
        entity=main.name,
        side=main.side,
        avg_price=main.avg_price,
        method=main.method,
        entry_net_qty=main.net_qty,
        hold_net_qty=hold_qty,
        hold_low_qty=low,
        hold_days=len(hold),
        flow="" if main.is_seller else hold_flow(main.net_qty, hold_qty),
    )


def _weekdays(start: date, end: date) -> int:
    return sum(1 for i in range((end - start).days + 1) if (start + timedelta(days=i)).weekday() < 5)


def attach_smart_money(
    review: TradeReview, host: str, *, fetch: Callable[..., list[InvestorDay]] | None = None
) -> int:
    """청산 건마다 SmartMoneyCheck 를 붙이고 붙인 건수를 돌려준다.
    종목코드를 확인한 건만, 최근 청산 종목부터 SMART_MONEY_MAX_CODES 종목까지.
    종목마다 마지막 청산일 기준으로 (첫 진입 ~ 마지막 청산 + 60거래일) 수급을 한 번 연속조회한다."""
    from trading.smart_money_tracker import LOOKBACK_DAYS

    if fetch is None:
        from trading.kiwoom_tr_manager import fetch_investor_history

        fetch = fetch_investor_history
    by_code: dict[str, list[RoundTrip]] = defaultdict(list)
    for t in review.trips:
        if t.code and t.code != UNKNOWN_CODE:
            by_code[t.code].append(t)
    recent = sorted(by_code.items(), key=lambda kv: max(t.exit_time for t in kv[1]), reverse=True)
    review.smart_checked = True
    attached = 0
    for code, trips in recent[:SMART_MONEY_MAX_CODES]:
        first = min(t.entry_time for t in trips).date()
        last = max(t.exit_time for t in trips).date()
        try:
            days = fetch(
                host, code, base_dt=f"{last:%Y%m%d}",
                min_rows=_weekdays(first, last) + LOOKBACK_DAYS + SMART_MONEY_ROW_MARGIN,
            )
        except Exception as exc:
            print(f"[review] {code} 주포 수급(ka10059) 조회 실패: {exc}", flush=True)
            continue
        for t in trips:
            t.smart = smart_money_check(days, t.entry_time, t.exit_time)
            attached += t.smart is not None
    return attached


# ---------------------------------------------------------------------------
# 집계
# ---------------------------------------------------------------------------


@dataclass
class TripStats:
    n: int
    wins: int
    win_rate: float
    total_pnl: float
    avg_pct: float
    avg_win_pct: float
    avg_loss_pct: float
    payoff: float | None  # 평균 수익금 ÷ 평균 손실금
    profit_factor: float | None  # 총수익 ÷ 총손실
    avg_hold_days: float


def trip_stats(trips: list[RoundTrip]) -> TripStats | None:
    if not trips:
        return None
    wins = [t for t in trips if t.pnl > 0]
    losses = [t for t in trips if t.pnl < 0]
    gain, loss = sum(t.pnl for t in wins), -sum(t.pnl for t in losses)
    mean = lambda xs: sum(xs) / len(xs) if xs else 0.0  # noqa: E731
    return TripStats(
        n=len(trips),
        wins=len(wins),
        win_rate=len(wins) / len(trips) * 100,
        total_pnl=sum(t.pnl for t in trips),
        avg_pct=mean([t.pnl_pct for t in trips]),
        avg_win_pct=mean([t.pnl_pct for t in wins]),
        avg_loss_pct=mean([t.pnl_pct for t in losses]),
        payoff=(gain / len(wins)) / (loss / len(losses)) if wins and losses and loss else None,
        profit_factor=gain / loss if loss else None,
        avg_hold_days=mean([t.hold_days for t in trips]),
    )


def correlation(xs: list[float], ys: list[float]) -> float | None:
    """피어슨 상관계수. 표본이 MIN_CORR_SAMPLES 미만이거나 한쪽 값이 모두 같으면 None."""
    if len(xs) < MIN_CORR_SAMPLES or len(xs) != len(ys):
        return None
    try:
        return statistics.correlation(xs, ys)
    except statistics.StatisticsError:
        return None


@dataclass
class ScoreAnalysis:
    scored: list[RoundTrip]  # 진입 종합 점수가 연결된 청산
    buckets: list[tuple[str, TripStats | None]]  # TRIP_SCORE_BUCKETS 순서
    contributions: dict[str, tuple[float | None, int]]  # 항목 → (청산 수익률과의 상관계수, 표본 수)


def analyze_scores(trips: list[RoundTrip]) -> ScoreAnalysis:
    """진입 종합 점수 구간별 성과 + 구성 항목(수급·차트·섹터·시황·유동성·재료)과 청산 수익률(%)의 상관계수."""
    from trading.trade_journal import SCORE_FIELDS, TOTAL_FIELD

    scored = [t for t in trips if TOTAL_FIELD in t.entry_scores]
    buckets = [
        (label, trip_stats([t for t in scored if lo <= t.entry_scores[TOTAL_FIELD] < hi]))
        for lo, hi, label in TRIP_SCORE_BUCKETS
    ]
    contributions = {}
    for item in SCORE_FIELDS:
        pairs = [(t.entry_scores[item], t.pnl_pct) for t in trips if item in t.entry_scores]
        contributions[item] = (correlation([p[0] for p in pairs], [p[1] for p in pairs]), len(pairs))
    return ScoreAnalysis(scored, buckets, contributions)


def format_score_analysis(review: TradeReview) -> list[str]:
    """[1] 전략별 성과 분석 — 진입 점수 구간별 승률·수익률 · 항목별 기여도(상관계수)."""
    from trading.report_format import SEP, section_title

    a = analyze_scores(review.trips)
    lines = [*section_title(1, "전략별 성과 분석 (진입 종합 점수 기준)")]
    if not a.scored:
        lines.append("* 진입 점수가 기록된 청산이 아직 없습니다 (auto buy · watch buy 주문부터 점수 기록)")
    for label, s in a.buckets:
        if s is None:
            lines.append(f"* 종합점수 {label} : 해당 없음")
            continue
        payoff = f"{s.payoff:.2f}" if s.payoff is not None else "-"
        lines.append(f"* 종합점수 {label} : 승률 {s.win_rate:.0f}% / 수익률 {s.avg_pct:+.2f}% (n={s.n} · 손익비 {payoff})")
    samples = max((n for _, n in a.contributions.values()), default=0)
    for item, (corr, _) in a.contributions.items():
        lines.append(f"* {item} 점수 기여도 : {corr:+.2f}" if corr is not None else f"* {item} 점수 기여도 : -")
    lines.append(
        f"> 기여도 = 진입 시점 항목 점수와 청산 수익률의 상관계수 (-1~+1 · n={samples} · {MIN_CORR_SAMPLES}건 미만이거나 점수가 모두 같으면 -)"
    )
    lines += [
        SEP,
        f"> 데이터 근거: logs/journal/order_journal.csv 기반 (종목코드 조인 · 점수 연결 {len(a.scored)}/{len(review.trips)}건"
        + (f" · 코드 미확인(Unknown) {review.unknown_codes}건은 종목명으로 연결" if review.unknown_codes else "")
        + ")",
    ]
    return lines


def _horizon_text(rows: list[dict], h: int, *, hit=lambda r: r > 0) -> str:
    rets = [v for v in (to_float(r.get(f"ret{h}"), None) for r in rows) if v is not None]
    if not rets:
        return f"{h}일 -"
    hits = sum(1 for v in rets if hit(v))
    return f"{h}일 {sum(rets) / len(rets):+.2f}% (적중 {hits / len(rets) * 100:.0f}%, n={len(rets)})"


def _is_sell_action(action: str) -> bool:
    return action in SELL_ACTIONS or action.startswith("부분 매도")


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------


def _won(value: float) -> str:
    return f"{round(value):+,}원"


def _smart_trip_lines(t: RoundTrip) -> list[str]:
    """청산 건별 [주포평단괴리] · [보유중수급]."""
    s = t.smart
    if s is None:
        return [" - [주포평단괴리] - · [보유중수급] - (수급 데이터 없음 · 종목코드 미확인 또는 조회 실패)"]
    gap = t.main_gap_pct
    if gap is None:
        gap_text = f"- ({s.entity} 평단 산출 불가 · {s.method})"
    else:
        ref = "순매도일 VWAP 저항선" if s.is_seller else "평단"
        gap_text = f"{gap:+.2f}% (진입 {round(t.entry_price):,}원 · {s.entity} {ref} {round(s.avg_price):,}원)"
    if s.is_seller:
        flow_text = f"판정 제외 (진입 전 60일 {s.entity} 순매도 우위 · 하방 주포)"
    elif not s.flow:
        flow_text = "- (수량 데이터 없음)"
    else:
        low = f" · 보유 중 최저 {s.hold_low_qty:+,}주" if s.hold_low_qty is not None and s.hold_low_qty < min(0, s.hold_net_qty) else ""
        flow_text = (
            f"{s.flow} ({s.entity} 보유 {s.hold_days}거래일 순매수 {s.hold_net_qty:+,}주{low}"
            f" / 진입 전 60일 누적 {s.entry_net_qty:+,}주)"
        )
    return [f" - [주포평단괴리] {gap_text}", f" - [보유중수급] {flow_text}"]


def _trip_line(idx: int, t: RoundTrip, *, smart: bool = False) -> list[str]:
    from trading.trade_journal import strategy_label

    entry = strategy_label(t.entry_strategy) + (f" ({t.entry_reason.split(' (')[0]})" if t.entry_reason else "")
    lines = [
        f"{idx}. {t.name} {t.pnl_pct:+.2f}% ({_won(t.pnl)}) · {t.qty:,}주 · 보유 {t.hold_days:.1f}일",
        f" - 진입 {t.entry_time:%m/%d} {round(t.entry_price):,}원 · {entry}",
        f" - 청산 {t.exit_time:%m/%d} {t.exit_price:,}원 · {t.exit_category}",
    ]
    return lines + (_smart_trip_lines(t) if smart else [])


def _group_perf(trips: list[RoundTrip]) -> str:
    s = trip_stats(trips)
    return f"{s.n}건 · 승률 {s.win_rate:.0f}% · 평균 {s.avg_pct:+.2f}% · {_won(s.total_pnl)}"


def smart_money_lines(review: TradeReview) -> list[str]:
    """[주포 수급 복기] — 주포평단괴리 위·아래 진입 성과, 보유중수급(유지·감소·이탈)별 성과."""
    from trading.report_format import SEP
    from trading.smart_money_tracker import TRANSITION_SHARE

    out = [SEP, "[주포 수급 복기] (진입 전날까지 60거래일 주포 · 보유 기간 주포 순매수 수량)"]
    if not review.smart_checked:
        return out + ["> 로그인 후 복기하면 ka10059 일별 수급으로 진입 시점 주포 평단·보유 중 수급을 붙입니다"]
    linked = [t for t in review.trips if t.smart is not None]
    sellers = sum(1 for t in linked if t.smart.is_seller)
    out.append(f"* 연결: {len(linked)}/{len(review.trips)}건 (매수 주포 {len(linked) - sellers} · 하방 주포 {sellers})")
    gaps = [(t, g) for t in linked if not t.smart.is_seller and (g := t.main_gap_pct) is not None]
    if gaps:
        above = [t for t, g in gaps if g > 0]
        below = [t for t, g in gaps if g <= 0]
        avg_gap = sum(g for _, g in gaps) / len(gaps)
        out.append(f"* [주포평단괴리] 평균 {avg_gap:+.2f}% (n={len(gaps)})")
        if above:
            out.append(f" - 평단 위 진입: {_group_perf(above)}")
        if below:
            out.append(f" - 평단 이하 진입: {_group_perf(below)}")
    for flow in FLOW_ORDER:
        trips = [t for t in linked if t.smart.flow == flow]
        if trips:
            out.append(f"* [보유중수급] {flow}: {_group_perf(trips)}")
    if len(linked) < len(review.trips):
        out.append(
            f"> 미연결 {len(review.trips) - len(linked)}건: 종목코드 미확인 · 조회 실패 · 상장 10거래일 미만"
            f" · 조회 한도({SMART_MONEY_MAX_CODES}종목) 초과"
        )
    out.append(
        f"> 유지 = 보유 기간 순매수 ≥ 0 · 감소 = 순매도가 진입 전 60일 누적의 {TRANSITION_SHARE:.0%} 미만"
        f" · 이탈 = {TRANSITION_SHARE:.0%} 이상 (하방 주포는 판정 제외)"
    )
    return out


def format_review_report(review: TradeReview, signals: list[dict], *, returns_note: str = "") -> str:
    from trading.report_format import SEP, section_title
    from trading.signal_log import BUY_DECISION_SOURCES, HORIZONS, SCORE_SOURCES, SELL_DECISION_SOURCES, SOURCE_LABELS
    from trading.trade_journal import strategy_label
    from utils.trade_log_paths import mode_label_from_tag

    days = (review.end - review.start).days + 1
    lines = [*format_score_analysis(review), ""]
    lines += section_title(2, f"매매 복기 (최근 {days}일 · {mode_label_from_tag(review.mode_tag)})")
    stats = trip_stats(review.trips)
    lines.append(
        f"* 기간: {review.start:%m/%d} ~ {review.end:%m/%d} · 청산 {len(review.trips)}건"
        f" (종목 {len({t.name for t in review.trips})}개) · 미청산 {len(review.open_names)}종목"
    )
    if stats is None:
        lines.append("> 기간 안에 청산된 매매가 없습니다.")
    else:
        pf = f"{stats.profit_factor:.2f}" if stats.profit_factor is not None else "-"
        payoff = f"{stats.payoff:.2f}" if stats.payoff is not None else "-"
        lines += [
            f"* 승률: {stats.win_rate:.1f}% (수익 {stats.wins} / 손실 {stats.n - stats.wins}) · 손익비 {payoff} · Profit Factor {pf}",
            f"* 손익 합계: {_won(stats.total_pnl)} · 평균 {stats.avg_pct:+.2f}% (수익 평균 {stats.avg_win_pct:+.2f}% / 손실 평균 {stats.avg_loss_pct:+.2f}%)",
            f"* 평균 보유: {stats.avg_hold_days:.1f}일",
            "> 손익은 체결가 기준 (수수료·세금 제외)",
        ]
        groups: dict[str, list[RoundTrip]] = defaultdict(list)
        for t in review.trips:
            groups[strategy_label(t.entry_strategy)].append(t)
        lines += [SEP, "[진입 전략별]"]
        for idx, (name, trips) in enumerate(sorted(groups.items(), key=lambda kv: -len(kv[1])), 1):
            s = trip_stats(trips)
            lines.append(f"{idx}. {name}: {s.n}건 · 승률 {s.win_rate:.0f}% · {_won(s.total_pnl)} · 평균 {s.avg_pct:+.2f}%")
        groups = defaultdict(list)
        for t in review.trips:
            groups[t.exit_category].append(t)
        lines += [SEP, "[청산 사유별]"]
        for idx, (name, trips) in enumerate(sorted(groups.items(), key=lambda kv: -len(kv[1])), 1):
            s = trip_stats(trips)
            lines.append(f"{idx}. {name}: {s.n}건 · 평균 {s.avg_pct:+.2f}% · {_won(s.total_pnl)}")
        lines += smart_money_lines(review)
        smart = review.smart_checked
        ranked = sorted(review.trips, key=lambda t: t.pnl_pct, reverse=True)
        lines += [SEP, f"[베스트 {min(TOP_N, len(ranked))}]"]
        for idx, t in enumerate(ranked[:TOP_N], 1):
            lines += _trip_line(idx, t, smart=smart)
        best_ids = {id(t) for t in ranked[:TOP_N]}
        worst = [t for t in reversed(ranked) if id(t) not in best_ids][:TOP_N]
        if worst:
            lines += [SEP, f"[워스트 {len(worst)}]"]
            for idx, t in enumerate(worst, 1):
                lines += _trip_line(idx, t, smart=smart)
        with_reason = sum(1 for t in review.trips if t.entry_reason or t.exit_reason)
        lines.append(f"> 근거 기록 연결 {with_reason}/{len(review.trips)}건 (logs/journal/order_journal.csv · 종목코드 기준)")
    notes = []
    if review.unmatched_sells:
        notes.append(f"진입 기록 없는 매도 {review.unmatched_sells}건 제외 (최근 {ENTRY_LOOKBACK_DAYS}일 밖 매수 등)")
    if review.bad_rows:
        notes.append(f"가격 0 등 읽지 못한 체결 {review.bad_rows}행 제외 (log sync 로 보정 가능)")
    if review.weekend_rows:
        notes.append(f"주말 날짜 체결 {review.weekend_rows}행 제외 (휴장일 동기화가 직전 거래일 체결을 중복 기록)")
    lines += [f"> {n}" for n in notes]

    lines += ["", *section_title(3, "추천·판단 성과 (종합 점수 · 5/10/20거래일)")]
    start_key = f"{review.start:%Y%m%d}"
    recent = [r for r in signals if r.get("date", "") >= start_key]
    filled = [r for r in recent if r.get("ret5")]
    lines.append(f"* 기록 {len(recent)}건 · 5일 수익률 확정 {len(filled)}건" + (f" · {returns_note}" if returns_note else ""))
    if not filled:
        lines.append("> 아직 확정된 수익률이 없습니다 (기록 후 5거래일부터 집계).")
    else:
        scored = [r for r in filled if to_float(r.get("total"), None) is not None and r.get("source") in SCORE_SOURCES]
        lines += [SEP, "[종합 점수 구간별] (기록 시점 가격 대비 · 적중 = 이후 상승)"]
        for lo, hi, label in SCORE_BUCKETS:
            rows = [r for r in scored if lo <= to_float(r["total"]) < hi]
            if rows:
                lines.append(f"- {label}: " + " · ".join(_horizon_text(rows, h) for h in HORIZONS))
        lines += [SEP, "[출처별]"]
        for source in SCORE_SOURCES:
            rows = [r for r in scored if r.get("source") == source]
            if rows:
                lines.append(f"- {SOURCE_LABELS[source]}: " + " · ".join(_horizon_text(rows, h) for h in HORIZONS))
        actions = [r for r in filled if r.get("source") == "real_anal" and r.get("action")]
        if actions:
            lines += [SEP, "[타사 계좌 대응 액션별] (적중 = 매도 계열은 이후 하락, 보유 계열은 이후 상승)"]
            for action in sorted({r["action"] for r in actions}):
                rows = [r for r in actions if r["action"] == action]
                hit = (lambda v: v < 0) if _is_sell_action(action) else (lambda v: v > 0)
                lines.append(f"- {action}: " + " · ".join(_horizon_text(rows, h, hit=hit) for h in HORIZONS))
    lines += decision_lines(recent, BUY_DECISION_GROUPS, BUY_DECISION_SOURCES, buy=True)
    lines += decision_lines(recent, SELL_DECISION_GROUPS, SELL_DECISION_SOURCES, buy=False)
    lines += ["", *external_trend_lines(recent)]
    lines += [SEP, "> AI 해설이 필요하면 anss {일수} (체결 로그 AI 분석)"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 매수·매도 판단 사후 검증 · 타사 계좌 추이 (signal_log)
# ---------------------------------------------------------------------------

def _below(r: dict) -> bool:
    from trading.signal_log import NOTE_BELOW_SCORE

    return str(r.get("note") or "").startswith(NOTE_BELOW_SCORE)


def _is(action: str):
    return lambda r: r.get("action") == action


_UP = lambda v: v > 0  # noqa: E731
_DOWN = lambda v: v < 0  # noqa: E731
BUY_DECISION_GROUPS = (  # (라벨, 행 조건, 적중 조건)
    ("매수 주문", _is("매수 주문"), _UP),
    ("매수 스킵 · 점수 미달", lambda r: _is("매수 스킵")(r) and _below(r), _DOWN),
    ("매수 스킵 · 필터·예산·악재", lambda r: _is("매수 스킵")(r) and not _below(r), _DOWN),
    ("매수 실패", _is("매수 실패"), _UP),
)
SELL_DECISION_GROUPS = (
    ("매도 대상 (승인 요청)", _is("매도 대상"), _DOWN),
    ("매도 스킵 · 점수 미달", lambda r: _is("매도 스킵")(r) and _below(r), _UP),
    ("매도 스킵 · 누적 목표 달성", lambda r: _is("매도 스킵")(r) and not _below(r), _UP),
    ("매도 보류 (매매 차단)", _is("매도 보류"), _UP),
)


def _day(r: dict) -> str:
    d = str(r.get("date") or "")
    return f"{d[4:6]}/{d[6:8]}" if len(d) == 8 else d


def decision_lines(recent: list[dict], groups, sources: tuple[str, ...], *, buy: bool) -> list[str]:
    """매수(또는 매도) 판단별 건수와 이후 5/10/20일 수익률 · 적중률, 놓친 기회 TOP N."""
    from trading.report_format import SEP
    from trading.signal_log import HORIZONS, SOURCE_LABELS

    rows = [r for r in recent if r.get("source") in sources and r.get("action")]
    if buy:
        title = "[매수 판단 사후 검증] (적중 = 매수 주문은 이후 상승 · 매수 스킵은 이후 하락)"
    else:
        title = "[매도 판단 사후 검증] (적중 = 매도 대상은 이후 하락 · 매도 스킵·보류는 이후 상승)"
    out = [SEP, title]
    if not rows:
        what = " · ".join(SOURCE_LABELS[s] for s in sources)
        return out + [f"- 기록 없음 ({what} 실행부터 기록)"]
    for label, match, hit in groups:
        group = [r for r in rows if match(r)]
        if not group:
            continue
        done = [r for r in group if r.get("ret5")]
        perf = " · ".join(_horizon_text(done, h, hit=hit) for h in HORIZONS) if done else "수익률 미확정"
        out.append(f"- {label}: {len(group)}건 · {perf}")
    skipped = [r for r in rows if r.get("action") in (("매수 스킵",) if buy else ("매도 스킵", "매도 보류"))]
    missed = [r for r in skipped if (v := to_float(r.get("ret5"), None)) is not None and (v > 0 if buy else v < 0)]
    missed.sort(key=lambda r: to_float(r["ret5"]), reverse=buy)
    for r in missed[:TOP_N]:
        kind = "놓친 상승" if buy else "놓친 하락"
        score = f" {r['total']}점" if r.get("total") else ""
        out.append(f"  > {kind}: {r.get('name')} {_day(r)}{score} → 5일 {to_float(r['ret5']):+.2f}% ({r.get('note') or r.get('action')})")
    return out


def external_trend_lines(recent: list[dict]) -> list[str]:
    """[4] 타사 계좌 추이 (watch real) — 계좌별 첫·마지막 기록일의 비중 가중 수익률, 보유 종목 이후 수익률, 최대 손실 종목."""
    from trading.report_format import section_title
    from trading.signal_log import HORIZONS

    rows = [r for r in recent if r.get("source") == "real_eval" and r.get("account")]
    out = [*section_title(4, "타사 계좌 추이 (watch real)")]
    if not rows:
        return out + ["* 기록 없음 (watch real {계좌} 실행 · 장중 정기 점검부터 하루 1회 기록)"]
    for account in sorted({r["account"] for r in rows}):
        acc = [r for r in rows if r["account"] == account]
        days = sorted({r["date"] for r in acc})

        def weighted(day: str) -> float | None:
            snap = [(w, p) for r in acc if r["date"] == day
                    if (w := to_float(r.get("weight"), None)) is not None and (p := to_float(r.get("pnl_pct"), None)) is not None]
            total = sum(w for w, _ in snap)
            return sum(w * p for w, p in snap) / total if total else None

        first, last = weighted(days[0]), weighted(days[-1])
        last_rows = [r for r in acc if r["date"] == days[-1]]
        trend = f"{_day({'date': days[0]})} {first:+.1f}% → {_day({'date': days[-1]})} {last:+.1f}%" if first is not None and last is not None else "-"
        out.append(f"* {account}: {trend} (기록 {len(days)}일 · 최근 {len(last_rows)}종목 · 비중 가중 수익률)")
        done = [r for r in acc if r.get("ret5")]
        if done:
            out.append(" - 보유 종목 이후: " + " · ".join(_horizon_text(done, h) for h in HORIZONS))
        worst = min(last_rows, key=lambda r: to_float(r.get("pnl_pct")))
        if to_float(worst.get("pnl_pct"), None) is not None:
            out.append(f" - 최대 손실: {worst.get('name')} {to_float(worst['pnl_pct']):+.1f}% (비중 {to_float(worst.get('weight')):.1f}%)")
    return out
