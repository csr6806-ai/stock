"""매매 복기 (복기 [일수]) — 체결 기록 · 주문 근거 · 추천 성과를 한 리포트로.

  [1] 기대값 복기   : 진입 종합 점수 구간(70~79·80~89·90+)·시황 국면별 기대값(승률×평균수익−패율×|평균손실|)
                     · 셀온(재료 소멸) 분할 청산 건수·평균 방어 수익률 · 음수 구간은 진입 하한 상향 권고.
  [1] 청산 효율 MFE/MAE : auto_stop 청산 사유의 MFE·MAE·수익 포획률 · Pre-TP1 직전 되돌림 손절 집계.
  [전략·매매 복기] : 체결 CSV(logs/YYYYMMDD_{모드}.csv)를 종목별 선입선출(FIFO)로 매수 → 매도를 짝지어
                     청산 건마다 진입·청산 가격, 손익, 보유 기간, 진입 전략·근거, 청산 사유를 만든다.
                     승률 · 손익비(평균 수익 ÷ 평균 손실) · Profit Factor(총수익 ÷ 총손실) · 전략별 · 청산 사유별 · 베스트/워스트.
                     손익은 매수/매도 수수료·증권거래세 반영 세후 기준 — 계좌 실현손익은 일일 리포트(ka10074) 참고.
  [3] 추천·판단 성과 : signal_log(recmtotal · auto buy · watch · 타사 계좌 분석) 의 5·10·20거래일 수익률을
                     종합 점수 구간별 · 출처별 · 대응 액션별로 집계 (액션 적중 = 매도 계열은 이후 하락, 보유 계열은 이후 상승).
                     + 매수·매도 판단(주문 / 점수 미달 스킵 / 필터 스킵 / 보류) 사후 검증과 놓친 상승·하락 TOP N
  [4] 타사 계좌 추이 : watch real 스냅샷(real_eval) 계좌별 비중 가중 수익률 추이 · 보유 종목 이후 수익률 · 최대 손실
  [5] 진입 지연 분석 : 청산 건의 매수 주문(order_journal 일시, 없으면 체결 시각)을 같은 날·같은 종목의 signal_log 와 매칭.
  [7] 진입·보유 효율 : order_journal 진입 시각·체결 청산 시각으로 보유 시간, 시각대/기간별 성과, 일봉 고가 대비 보존
                     신호 = 주문 전 매수 기준 점수(auto buy min_score) 이상을 처음 기록한 행 → 지연 시간 · Score Drift
                     (주문 시점 점수 − 신호 점수) · 진입가 괴리(진입가 ÷ 신호 시점 가격 − 1, 추격 매수) 구간별 승률·수익률.
                     행 단위 데이터셋은 logs/review/entry_latency.csv (export_latency_dataset · Alpha Decay 학습용).
  [11] 섹터 주도주/순환매 : order_journal 진입 '섹터' 점수 구간(80+·50~79·50미만) 승률·수익률 · 섹터 내 대장주 성과
                     · Sector Decay(진입 대비 청산 섹터 점수 하락) 보유 일수·손익 · sector_map.json 업종명 보정.
  근거 연결       : trade_journal(주문 근거) 에서 같은 종목코드·구분·같은 날, 체결 시각 + JOURNAL_GRACE_SEC 이전의
                     가장 늦은 기록을 진입·청산 근거로 붙인다 (근거는 주문 응답 뒤에 남아 체결 감지보다 몇 초 늦을 수 있음).
                     연결 여부는 저널 행을 찾았는지로 판정 (수동 주문처럼 사유 칸이 비어도 연결) · 연결률(journal_coverage)은
                     저널 도입(첫 기록) 이후 주문만 분모로 센다 — 도입 이전 매매는 기록이 없어 연결 대상이 아니다.
                     진입 근거의 종합 점수 구성(수급·차트·섹터·시황·유동성·재료)은 청산 건의 entry_scores 로 이어진다.
  종목코드        : 체결 CSV 의 종목코드 열 → 없으면(예전 형식) 같은 이름의 다른 체결·주문 근거에서 코드를 찾고,
                     그래도 없으면 UNKNOWN_CODE 로 두고 종목명끼리 짝짓는다 (누락 없이 복기, 근거 연결만 이름 기준).
  [전략별 성과 분석] : 진입 종합 점수 구간별 승률·수익률·손익비 + 구성 항목 점수와 청산 수익률의 상관계수(기여도).
  [주포 수급 복기] : 청산 건마다 ka10059 일별 수급으로 smart_money_tracker 주포를 재구성 (attach_smart_money).
                     주포평단괴리 = 진입가 ÷ 진입 전날까지 60거래일 주포 평단가(순매수일 VWAP) − 1 (체결 시점에 알 수 있던 값만)
                     보유중수급   = 진입일~청산일 주포 순매수 수량 누적 → 유지(≥0) / 감소 / 이탈(순매도 ≥ 진입 전 누적 × 30%)
  [미체결 추격·재주문 복기] : buy_followup / sell_followup 영속 로그(jsonl) — 추격 가드 취소·정정·매도 재주문 집계.
  진입을 찾으려고 복기 기간보다 ENTRY_LOOKBACK_DAYS 일 앞의 체결까지 읽는다.
"""

from __future__ import annotations

import csv
import json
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
# 기대값(Expectancy) 전용 구간 — 복기 [1] 스코어 구간별 기대값
EXPECTANCY_SCORE_BUCKETS = ((70, 80, "70~79점"), (80, 90, "80~89점"), (90, 101, "90+점"))
MIN_CORR_SAMPLES = 3
CORR_HINT_MIN_SAMPLES = 10  # 이 미만이면 리포트에 참고용 경고
UNKNOWN_CODE = "Unknown"
SELL_ACTIONS = ("전량 손절", "전량 익절", "비중 축소")  # 부분 매도는 '부분 매도 50%' 처럼 비율이 붙어 접두로 판별
_TOTAL_IN_REASON = re.compile(r"종합 (\d+)점")
_MFE_IN_REASON = re.compile(r"MFE\s*([+-]?\d+(?:\.\d+)?)\s*%", re.I)
_MAE_IN_REASON = re.compile(r"MAE\s*([+-]?\d+(?:\.\d+)?)\s*%", re.I)
_PRE_TP1_IN_REASON = re.compile(r"Pre[\s\-]?TP1", re.I)
JOURNAL_GRACE_SEC = 120  # 주문 근거가 체결 감지보다 늦게 기록돼도 같은 주문으로 인정하는 시간
SMART_MONEY_MAX_CODES = 20  # 복기 1회에 주포 수급을 조회할 최대 종목 수 (최근 청산 종목 우선, 종목당 ka10059 금액·수량)
SMART_MONEY_ROW_MARGIN = 5  # 평일 수로 어림한 필요 거래일에 더하는 여유분
FLOW_KEEP, FLOW_DECREASE, FLOW_EXIT = "유지", "감소", "이탈"
FLOW_ORDER = (FLOW_KEEP, FLOW_DECREASE, FLOW_EXIT)
# [5] 진입 지연 분석
ORDER_BASIS_JOURNAL, ORDER_BASIS_FILL = "주문", "체결"
SIGNAL_TOLERANCE_SEC = 60  # 매수 판단 기록이 주문 직후에 남는 경우(auto buy)·분 단위 예전 기록을 같은 신호로 인정
LATENCY_BUCKETS = ((0, 60, "1분 이내"), (60, 300, "1~5분"), (300, 600, "5~10분"), (600, float("inf"), "10분 초과"))
DRIFT_FLAT_PTS = 3  # |Score Drift| < 3점 = 유지
CHASE_PCT = 2.0  # 진입가가 신호 시점 가격보다 2% 이상 높으면 추격 매수
LATENCY_DATASET_PATH = Path(__file__).resolve().parent.parent / "logs" / "review" / "entry_latency.csv"
LATENCY_FIELDS = [
    "code", "name", "entry_strategy", "signal_source", "signal_time", "order_time", "order_basis", "latency_sec",
    "signal_score", "signal_supply", "signal_chart", "signal_aux", "order_score", "score_drift",
    "signal_price", "entry_price", "price_drift_pct", "exit_time", "exit_price", "pnl_pct", "hold_days", "exit_category",
]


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
    order_time: datetime | None = None  # 주문 근거(order_journal) 일시 — 없으면 체결 시각만 안다
    linked: bool = False  # 주문 근거 행을 찾음 (사유 칸이 비어도 True)


HOLD_EFF_MAX_CODES = 25
MIN_RETENTION_PEAK_PCT = 0.5  # 정점 수익률이 이보다 작으면 보존율 집계 제외


@dataclass(frozen=True)
class HoldEfficiency:
    """[7] 진입·보유 효율 — order_journal 진입 시각 기준."""

    entry_clock: datetime
    hold_sec: float
    peak_return_pct: float | None
    profit_retention_pct: float | None
    peak_note: str = ""


@dataclass(frozen=True)
class EntryLatency:
    """청산 건 하나의 신호 → 주문 지연 (복기 [5]). 신호 = 같은 날 주문 전 매수 기준 점수 이상을 처음 기록한 signal_log 행."""

    signal_time: datetime
    order_time: datetime
    order_basis: str  # ORDER_BASIS_JOURNAL(주문 근거 일시) / ORDER_BASIS_FILL(주문 근거가 없어 체결 시각)
    signal_source: str  # recmtotal · watch · auto_buy · watch_buy
    signal_score: float  # 신호 시점 종합 점수
    order_score: float | None  # 주문 시점 종합 점수 (주문 근거 점수 → 없으면 주문 직전 최신 신호 점수)
    signal_price: float  # 신호 기록 시점 가격
    signal_supply: float | None = None  # 신호 시점 특징값 (수급 · 차트 · 환경·재료 0~100)
    signal_chart: float | None = None
    signal_aux: float | None = None

    @property
    def latency_sec(self) -> int:
        return max(0, round((self.order_time - self.signal_time).total_seconds()))

    @property
    def score_drift(self) -> float | None:
        """Score Drift = 주문 시점 점수 − 신호 시점 점수 (음수 = 점수가 꺾인 뒤 진입)."""
        return None if self.order_score is None else self.order_score - self.signal_score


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
    exit_scores: dict[str, float] = field(default_factory=dict)  # 청산 근거 점수 (복기 [11] Sector Decay)
    smart: SmartMoneyCheck | None = None  # attach_smart_money 로 채움
    entry_order_time: datetime | None = None  # 첫 매수분의 주문 근거 일시 (order_journal)
    latency: EntryLatency | None = None  # attach_entry_latency 로 채움
    hold_eff: HoldEfficiency | None = None  # attach_holding_efficiency 로 채움
    entry_linked: bool = False  # 진입 주문 근거 행을 찾음
    exit_linked: bool = False  # 청산 주문 근거 행을 찾음
    sector_name: str = ""  # sector_map · 종목 메타 업종명 (복기 [11])
    mfe_pct: float | None = None  # 보유 중 최대 유리 변동폭(%) · exit_reason 파싱
    mae_pct: float | None = None  # 보유 중 최대 불리 변동폭(%)
    pre_tp1_armed: bool = False  # Pre-TP1 방어 발동 기록

    @property
    def price_drift_pct(self) -> float | None:
        """[진입가 괴리] 진입가 ÷ 신호 시점 가격 − 1 (%). 양수가 클수록 신호 뒤 오른 가격에 추격 매수."""
        sig = self.latency.signal_price if self.latency else 0
        return (self.entry_price / sig - 1) * 100 if sig else None

    @property
    def main_gap_pct(self) -> float | None:
        """[주포평단괴리] 진입가 ÷ 주포 평단가 − 1 (%). 양수 = 주포보다 비싸게 진입."""
        avg = self.smart.avg_price if self.smart else None
        return (self.entry_price / avg - 1) * 100 if avg else None

    @property
    def gross_pnl(self) -> float:
        return (self.exit_price - self.entry_price) * self.qty

    @property
    def gross_pnl_pct(self) -> float:
        return (self.exit_price / self.entry_price - 1) * 100 if self.entry_price else 0.0

    @property
    def pnl(self) -> float:
        """세후 원화 순손익 (수수료·거래세 차감)."""
        from utils.trade_costs import net_pnl_won

        return float(net_pnl_won(self.entry_price, self.exit_price, self.qty))

    @property
    def pnl_pct(self) -> float:
        """세후 순수익률 % — 기대값·승률 집계 기준."""
        from utils.trade_costs import net_return_pct

        return net_return_pct(self.entry_price, self.exit_price) if self.entry_price else 0.0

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

    @property
    def capture_ratio(self) -> float:
        """수익 포획률 = 실현수익률 / MFE. MFE <= 0 이면 0.0."""
        from trading.auto_stop import capture_ratio as _cap

        mfe = self.mfe_pct if self.mfe_pct is not None else parse_mfe_pct(self.exit_reason)
        if mfe is None:
            return 0.0
        return _cap(self.pnl_pct, mfe)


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
    hold_eff_checked: bool = False
    latency_min_score: int | None = None  # attach_entry_latency 의 신호 기준 점수 (None = 아직 매칭 안 함)
    journal_since: datetime | None = None  # 이 모드 주문 근거의 첫 기록 시각 (없으면 None)


# ---------------------------------------------------------------------------
# 체결 읽기 · FIFO 짝짓기
# ---------------------------------------------------------------------------


def load_fills(start: date, end: date, mode_tag: str) -> tuple[list[Fill], int, int]:
    """기간 [start, end] 체결 CSV (현재 모드) → 시간순 Fill, 읽지 못한 행 수, 휴장 파일 행 수.
    주말과 거래소 휴장일 파일은 장마감 동기화가 직전 거래일 체결을 다시 적은 중복이라 읽지 않는다.
    모드별 파일과 구형식(legacy YYYYMMDD.csv)을 함께 읽는다."""
    from utils.trade_log_paths import legacy_log_csv_path, log_csv_path

    fills, bad, weekend = [], 0, 0
    day = start
    while day <= end:
        day_key = f"{day:%Y%m%d}"
        mode_path = log_csv_path(day_key, "real" if mode_tag == "real" else "paper")
        paths: list[Path] = []
        for p in (mode_path, legacy_log_csv_path(day_key)):
            if p.is_file() and p not in paths:
                paths.append(p)
        from utils.krx_calendar import is_krx_trading_day

        closed = not is_krx_trading_day(day)
        day += timedelta(days=1)
        if not paths:
            continue
        if closed:
            for path in paths:
                with path.open(encoding="utf-8-sig", newline="") as f:
                    weekend += sum(1 for row in csv.DictReader(f) if str(row.get("체결시간") or "")[:1].isdigit())
            continue
        for path in paths:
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
    first: datetime | None = None  # 첫 기록 시각 (연결률 분모 기준)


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
        index.first = when if index.first is None else min(index.first, when)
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
    """같은 종목(코드 우선, 모르면 이름)·구분·같은 날, 체결 시각 + JOURNAL_GRACE_SEC 이전의 가장 늦은 주문 근거."""
    rows = index.by_code.get((code, side)) if code and code != UNKNOWN_CODE else index.by_name.get((name, side))
    limit = when + timedelta(seconds=JOURNAL_GRACE_SEC)
    best = None
    for hit in rows or []:
        if hit.when > limit:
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
    review = TradeReview(since, since, mode_tag, journal_since=index.first)
    for f in fills:
        code = f.code or codes.get(f.name, "")
        key = code or f"{UNKNOWN_CODE}:{f.name}"
        code = code or UNKNOWN_CODE
        names[key] = f.name
        if f.side == "매수":
            hit = _journal_for(index, code, f.name, "buy", f.time)
            lots[key].append(
                _Lot(f.time, f.price, f.qty, f.strategy, hit.reason if hit else "", hit.scores if hit else {},
                     hit.when if hit else None, hit is not None)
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
                exit_scores=dict(exit_hit.scores) if exit_hit else {},
                entry_order_time=first.order_time, entry_linked=first.linked, exit_linked=exit_hit is not None,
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


_SIGNAL_TAG_CATALOG: tuple[tuple[str, str], ...] = (
    ("EVENT_TAILWIND_BUY", "OFFENSE"),
    ("US_LAG_CATCHUP", "OFFENSE"),
    ("KR_LEADER_DECOUPLING", "OFFENSE"),
    ("SUPER_RISK_ON", "OFFENSE"),
    ("US_GAP_OVEREXTENDED", "DEFENSE"),
    ("PRE_EVENT", "DEFENSE"),
    ("RISK_OFF", "DEFENSE"),
)


def _trip_tag_text(trip: RoundTrip) -> str:
    parts = [
        str(trip.entry_strategy or ""),
        str(trip.exit_strategy or ""),
        str(trip.entry_reason or ""),
        str(trip.exit_reason or ""),
    ]
    if trip.latency is not None:
        parts.append(str(trip.latency.signal_source or ""))
    return " ".join(parts).upper()


def _matched_signal_tag(text: str, tag: str) -> bool:
    if tag == "PRE_EVENT":
        return "PRE_EVENT" in text
    return tag in text


def signal_tag_metrics(days: int = 30, *, trips: list[RoundTrip] | None = None) -> dict:
    """공격·방어 신호 태그별 건수·승률·평균수익·손익비·기대값. 태그가 없으면 0건으로 남긴다."""
    rows_src = trips
    if rows_src is None:
        try:
            rows_src = list(review_trades(days).trips)
        except Exception:
            rows_src = []
    out_rows: list[dict] = []
    for tag, kind in _SIGNAL_TAG_CATALOG:
        matched = [trip for trip in rows_src if _matched_signal_tag(_trip_tag_text(trip), tag)]
        count = len(matched)
        wins = [trip.pnl_pct for trip in matched if trip.pnl_pct > 0]
        losses = [trip.pnl_pct for trip in matched if trip.pnl_pct <= 0]
        win_rate = (len(wins) / count * 100.0) if count else None
        avg_return = (sum(trip.pnl_pct for trip in matched) / count) if count else None
        avg_win = (sum(wins) / len(wins)) if wins else None
        avg_loss = (sum(losses) / len(losses)) if losses else None
        avg_rr = None
        if avg_win is not None and avg_loss is not None and avg_loss != 0:
            avg_rr = abs(avg_win / avg_loss)
        ev = None
        if count and win_rate is not None:
            wr = win_rate / 100.0
            ev = wr * (avg_win or 0.0) + (1.0 - wr) * (avg_loss or 0.0)
        out_rows.append(
            {
                "tag": "PRE_EVENT_*" if tag == "PRE_EVENT" else tag,
                "type": kind,
                "count": count,
                "win_rate_pct": None if win_rate is None else round(win_rate, 2),
                "avg_return_pct": None if avg_return is None else round(avg_return, 4),
                "avg_rr": None if avg_rr is None else round(avg_rr, 3),
                "ev_pct": None if ev is None else round(ev, 4),
            }
        )
    return {
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "days": days,
        "tags": out_rows,
        "data_warning": "",
    }


@dataclass(frozen=True)
class JournalCoverage:
    """주문 근거 연결률 — 분모는 저널 도입(첫 기록) 이후 주문만 (도입 전 매매는 연결할 기록이 없다)."""

    entry_linked: int
    entry_eligible: int
    exit_linked: int
    exit_eligible: int
    linked_trips: int  # 진입·청산 중 하나라도 연결된 청산 건
    eligible_trips: int  # 진입 또는 청산 주문이 저널 도입 이후인 청산 건
    pre_journal_trips: int  # 진입·청산 모두 저널 도입 이전


def journal_coverage(review: TradeReview) -> JournalCoverage:
    since = review.journal_since
    if since is None:
        return JournalCoverage(0, 0, 0, 0, 0, 0, len(review.trips))
    # 근거는 체결보다 최대 JOURNAL_GRACE_SEC 늦게 남으므로 그만큼 앞선 체결까지 도입 이후로 본다
    cut = since - timedelta(seconds=JOURNAL_GRACE_SEC)
    entries = [t for t in review.trips if t.entry_time >= cut]
    exits = [t for t in review.trips if t.exit_time >= cut]
    eligible = [t for t in review.trips if t.entry_time >= cut or t.exit_time >= cut]
    return JournalCoverage(
        entry_linked=sum(t.entry_linked for t in entries),
        entry_eligible=len(entries),
        exit_linked=sum(t.exit_linked for t in exits),
        exit_eligible=len(exits),
        linked_trips=sum(1 for t in eligible if t.entry_linked or t.exit_linked),
        eligible_trips=len(eligible),
        pre_journal_trips=len(review.trips) - len(eligible),
    )


def coverage_line(review: TradeReview) -> str:
    """'> 근거 연결 6/6건 (진입 2/2 · 청산 6/6 · 10/19 저널 도입 이후 주문 기준) · 10/19 저널 도입 이전 청산 17건은 기록 없음'."""
    c = journal_coverage(review)
    if review.journal_since is None:
        return f"> 근거 연결 -: 주문 근거 기록 없음 (logs/journal/order_journal.csv) · 청산 {c.pre_journal_trips}건"
    since = f"{review.journal_since:%m/%d}"
    line = (
        f"> 근거 연결 {c.linked_trips}/{c.eligible_trips}건 (진입 {c.entry_linked}/{c.entry_eligible}"
        f" · 청산 {c.exit_linked}/{c.exit_eligible} · {since} 저널 도입 이후 주문 기준)"
    )
    if c.pre_journal_trips:
        line += f" · {since} 저널 도입 이전 청산 {c.pre_journal_trips}건은 기록 없음"
    return line


def exit_category_line(idx: int, name: str, trips: list[RoundTrip]) -> str:
    """[청산 사유별] 한 줄 — 자동 청산 vs 매도 진단 승인 vs 수동 등 청산 방식별 승률·수익률·보유 기간 비교."""
    s = trip_stats(trips)
    return (
        f"{idx}. {name}: {s.n}건 · 승률 {s.win_rate:.0f}% · 평균 {s.avg_pct:+.2f}% · {_won(s.total_pnl)}"
        f" · 평균 보유 {s.avg_hold_days:.1f}일"
    )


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
# [5] 진입 지연 분석 — signal_log(신호) × order_journal(주문) 종목코드·날짜 매칭
# ---------------------------------------------------------------------------


def signal_time(row: dict) -> datetime | None:
    """signal_log 행 date(YYYYMMDD) + time(HH:MM:SS, 예전 HH:MM) → datetime. 형식이 틀리면 None."""
    stamp = f"{row.get('date') or ''} {row.get('time') or ''}".strip()
    for fmt in ("%Y%m%d %H:%M:%S", "%Y%m%d %H:%M"):
        try:
            return datetime.strptime(stamp, fmt)
        except ValueError:
            continue
    return None


def signal_index(signals: list[dict]) -> dict[str, list[tuple[datetime, dict]]]:
    """종목코드 → 시간순 [(신호 시각, 행)]. 매수 관점 종합 점수(SCORE_SOURCES)·점수·가격이 있는 행만."""
    from trading.signal_log import SCORE_SOURCES

    index: dict[str, list[tuple[datetime, dict]]] = defaultdict(list)
    for row in signals:
        when = signal_time(row)
        if when is None or row.get("source") not in SCORE_SOURCES:
            continue
        if to_float(row.get("total"), None) is None or not to_float(row.get("entry")):
            continue
        index[str(row.get("code") or "").strip()].append((when, row))
    for rows in index.values():
        rows.sort(key=lambda x: x[0])
    return index


def entry_latency(
    trip: RoundTrip, index: dict[str, list[tuple[datetime, dict]]], *, min_score: float
) -> EntryLatency | None:
    """주문 시각(주문 근거 → 없으면 체결 시각) 기준 같은 날·같은 종목에서 min_score 이상을 처음 기록한 신호.
    주문 시각 + SIGNAL_TOLERANCE_SEC 까지의 기록을 후보로 본다. 신호가 없으면 None (수동 매수 등)."""
    if not trip.code or trip.code == UNKNOWN_CODE:
        return None
    from trading.trade_journal import TOTAL_FIELD

    order_time = trip.entry_order_time or trip.entry_time
    basis = ORDER_BASIS_JOURNAL if trip.entry_order_time else ORDER_BASIS_FILL
    limit = order_time + timedelta(seconds=SIGNAL_TOLERANCE_SEC)
    rows = [(w, r) for w, r in index.get(trip.code, []) if w.date() == order_time.date() and w <= limit]
    first = next(((w, r) for w, r in rows if to_float(r.get("total")) >= min_score), None)
    if first is None:
        return None
    when, row = first
    order_score = trip.entry_scores.get(TOTAL_FIELD)
    if order_score is None:
        order_score = to_float(rows[-1][1].get("total"))
    return EntryLatency(
        signal_time=when,
        order_time=order_time,
        order_basis=basis,
        signal_source=str(row.get("source") or ""),
        signal_score=to_float(row.get("total")),
        order_score=float(order_score),
        signal_price=to_float(row.get("entry")),
        signal_supply=to_float(row.get("supply"), None),
        signal_chart=to_float(row.get("chart"), None),
        signal_aux=to_float(row.get("aux"), None),
    )


def attach_entry_latency(review: TradeReview, signals: list[dict], *, min_score: float | None = None) -> int:
    """청산 건마다 EntryLatency 를 붙이고 붙인 건수를 돌려준다. min_score 기본 = auto buy 매수 기준 점수(settings)."""
    if min_score is None:
        from utils.settings import get_auto_buy_settings

        min_score = get_auto_buy_settings()["min_score"]
    index = signal_index(signals)
    review.latency_min_score = int(min_score)
    for t in review.trips:
        t.latency = entry_latency(t, index, min_score=min_score)
    return sum(1 for t in review.trips if t.latency is not None)


def latency_bucket(sec: float) -> str:
    """지연 시간(초) → LATENCY_BUCKETS 라벨 (경계값은 아래 구간: 60초 = 1분 이내)."""
    for lo, hi, label in LATENCY_BUCKETS:
        if sec <= hi and (sec > lo or lo == 0):
            return label
    return LATENCY_BUCKETS[-1][2]


def _latency_row(t: RoundTrip) -> dict:
    lat = t.latency
    fmt = lambda v, p=2: "" if v is None else f"{v:.{p}f}"  # noqa: E731
    return {
        "code": t.code, "name": t.name, "entry_strategy": t.entry_strategy, "signal_source": lat.signal_source,
        "signal_time": f"{lat.signal_time:%Y-%m-%d %H:%M:%S}", "order_time": f"{lat.order_time:%Y-%m-%d %H:%M:%S}",
        "order_basis": lat.order_basis, "latency_sec": lat.latency_sec,
        "signal_score": fmt(lat.signal_score, 1), "signal_supply": fmt(lat.signal_supply, 1),
        "signal_chart": fmt(lat.signal_chart, 1), "signal_aux": fmt(lat.signal_aux, 1),
        "order_score": fmt(lat.order_score, 1), "score_drift": fmt(lat.score_drift, 1),
        "signal_price": fmt(lat.signal_price, 0), "entry_price": fmt(t.entry_price, 0),
        "price_drift_pct": fmt(t.price_drift_pct), "exit_time": f"{t.exit_time:%Y-%m-%d %H:%M:%S}",
        "exit_price": t.exit_price, "pnl_pct": fmt(t.pnl_pct), "hold_days": fmt(t.hold_days), "exit_category": t.exit_category,
    }


def export_latency_dataset(review: TradeReview, path: Path | None = None) -> int:
    """신호 시점 특징값 · 주문 시점 차이 · 결과 수익률을 logs/review/entry_latency.csv 에 누적 (Alpha Decay 학습용).
    같은 (종목코드 · 신호 시각 · 주문 시각 · 청산 시각) 행은 최신 값으로 교체. 임시 파일 → replace. 쓴 행 수 반환."""
    path = path or LATENCY_DATASET_PATH
    rows = [_latency_row(t) for t in review.trips if t.latency is not None]
    if not rows:
        return 0
    key = lambda r: (r["code"], r["signal_time"], r["order_time"], r["exit_time"])  # noqa: E731
    merged: dict[tuple, dict] = {}
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                merged[key(r)] = r
    for r in rows:
        merged[key(r)] = r
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=LATENCY_FIELDS, extrasaction="ignore", restval="")
        writer.writeheader()
        writer.writerows(sorted(merged.values(), key=lambda r: (r["order_time"], r["code"])))
    tmp.replace(path)
    return len(rows)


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


def expectancy_pct(stats: TripStats | None) -> float | None:
    """승률×평균수익 − 패율×|평균손실|. 0건이면 None (폴백)."""
    if stats is None or stats.n <= 0:
        return None
    win_p = stats.wins / stats.n
    loss_p = 1.0 - win_p
    return win_p * float(stats.avg_win_pct) - loss_p * abs(float(stats.avg_loss_pct))


def _regime_label(market_100: float | None) -> str:
    """진입 '시황' 점수 → 국면 라벨."""
    if market_100 is None:
        return "미분류"
    if market_100 >= 60:
        return "Bull"
    if market_100 >= 40:
        return "Neutral"
    return "Bear"


def is_sell_on_news_exit(trip: RoundTrip) -> bool:
    text = f"{trip.exit_reason} {trip.exit_category} {trip.exit_strategy}"
    return any(k in text for k in ("재료 소멸", "Sell on News", "셀온", "event_exit"))


def expectancy_score_bands(
    trips: list[RoundTrip],
    *,
    buckets: tuple[tuple[int, int, str], ...] | None = None,
) -> list[tuple[str, TripStats | None, float | None]]:
    """진입 종합 점수 구간별 (label, stats|None, expectancy|None)."""
    from trading.trade_journal import TOTAL_FIELD

    bands = buckets or EXPECTANCY_SCORE_BUCKETS
    scored = [t for t in trips if TOTAL_FIELD in t.entry_scores]
    out: list[tuple[str, TripStats | None, float | None]] = []
    for lo, hi, label in bands:
        bucket = [t for t in scored if lo <= t.entry_scores[TOTAL_FIELD] < hi]
        stats = trip_stats(bucket)
        out.append((label, stats, expectancy_pct(stats)))
    return out


def expectancy_by_regime(trips: list[RoundTrip]) -> list[tuple[str, TripStats | None, float | None]]:
    """시황 점수 기반 국면별 기대값."""
    from trading.trade_journal import TOTAL_FIELD

    scored = [t for t in trips if TOTAL_FIELD in t.entry_scores]
    groups: dict[str, list[RoundTrip]] = {"Bull": [], "Neutral": [], "Bear": [], "미분류": []}
    for t in scored:
        mkt = t.entry_scores.get("시황")
        try:
            mkt_f = float(mkt) if mkt is not None else None
        except (TypeError, ValueError):
            mkt_f = None
        groups[_regime_label(mkt_f)].append(t)
    out: list[tuple[str, TripStats | None, float | None]] = []
    for label in ("Bull", "Neutral", "Bear", "미분류"):
        stats = trip_stats(groups[label])
        if stats is None and label == "미분류":
            continue
        out.append((label, stats, expectancy_pct(stats)))
    return out


def parse_mfe_pct(reason: str) -> float | None:
    m = _MFE_IN_REASON.search(reason or "")
    return float(m.group(1)) if m else None


def parse_mae_pct(reason: str) -> float | None:
    m = _MAE_IN_REASON.search(reason or "")
    return float(m.group(1)) if m else None


def parse_pre_tp1_armed(reason: str) -> bool:
    return bool(_PRE_TP1_IN_REASON.search(reason or ""))


def _trailing_outcome_rows(days: int | None = None) -> list[dict]:
    """트레일링 청산 JSONL. 파일 없음·손상 줄은 건너뛴다."""
    try:
        from trading import trailing_stop as ts

        path = ts._OUTCOME_PATH
    except Exception:
        return []
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    cutoff = None
    if days is not None:
        try:
            span = max(0, int(days))
        except (TypeError, ValueError):
            span = 14
        if span:
            cutoff = datetime.now().timestamp() - span * 86400
    rows: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if cutoff is not None:
            ts_text = str(row.get("ts") or "")
            try:
                when = datetime.strptime(ts_text[:19], "%Y-%m-%dT%H:%M:%S").timestamp()
            except ValueError:
                continue
            if when < cutoff:
                continue
        rows.append(row)
    return rows


def _safe_float(value: object) -> float | None:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN
        return None
    return num


def _capture_ratio(exit_pct: float | None, mfe_pct: float | None, stored: object = None) -> float:
    if mfe_pct is None or mfe_pct <= 0:
        return 0.0
    if exit_pct is not None:
        return round(exit_pct / mfe_pct, 4)
    stored_f = _safe_float(stored)
    return stored_f if stored_f is not None else 0.0


def summarize_trailing_outcomes(days: int = 14) -> dict:
    """구조화 트레일링 청산 집계. 기존 요약 함수를 호출하고 표본·포획률을 보강한다."""
    conf = _skip_cfg(None)
    try:
        min_samples = int(conf.get("min_review_samples", 5))
    except (TypeError, ValueError):
        min_samples = 5
    empty = {
        "count": 0,
        "avg_mfe_pct": None,
        "avg_mae_pct": None,
        "avg_giveback_pct": None,
        "avg_capture_ratio": None,
        "by_regime": {},
        "sample_ok": False,
    }
    try:
        span = max(0, int(days))
    except (TypeError, ValueError):
        span = 14
    try:
        from trading.trailing_stop import summarize_trailing_outcomes as _base_summary

        _base_summary(days=span)
    except Exception:
        return empty
    rows = _trailing_outcome_rows(span)
    if not rows:
        return empty

    def _avg(key: str) -> float | None:
        vals = [v for v in (_safe_float(row.get(key)) for row in rows) if v is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    captures = []
    for row in rows:
        mfe = _safe_float(row.get("mfe_pct"))
        exit_pct = _safe_float(row.get("exit_pct"))
        captures.append(_capture_ratio(exit_pct, mfe, row.get("capture_ratio")))
    by_regime: dict[str, dict] = {}
    for row in rows:
        regime = str(row.get("regime") or row.get("market_state") or "").strip()
        if not regime:
            continue
        bucket = by_regime.setdefault(regime, {"count": 0, "capture_sum": 0.0})
        bucket["count"] += 1
        mfe = _safe_float(row.get("mfe_pct"))
        exit_pct = _safe_float(row.get("exit_pct"))
        bucket["capture_sum"] += _capture_ratio(exit_pct, mfe, row.get("capture_ratio"))
    for regime, bucket in by_regime.items():
        n = int(bucket["count"]) or 1
        by_regime[regime] = {
            "count": int(bucket["count"]),
            "avg_capture_ratio": round(float(bucket["capture_sum"]) / n, 4),
        }
    count = len(rows)
    return {
        "count": count,
        "avg_mfe_pct": _avg("mfe_pct"),
        "avg_mae_pct": _avg("mae_pct"),
        "avg_giveback_pct": _avg("giveback_pct"),
        "avg_capture_ratio": round(sum(captures) / len(captures), 4) if captures else None,
        "by_regime": by_regime,
        "sample_ok": count >= min_samples,
    }


def format_trailing_review_block(summary: dict, *, min_samples: int = 5) -> list[str]:
    """트레일링 청산 효율 복기. 자동 파라미터 변경 없음."""
    try:
        count = int(summary.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    try:
        floor = max(1, int(min_samples))
    except (TypeError, ValueError):
        floor = 5
    if count <= 0:
        return ["* 트레일링 복기: 누적 데이터 없음 (PR #158 이후 청산 발생 시 자동 집계)"]
    if count < floor:
        return [f"* 트레일링 복기: {count}건 (표본 부족 — {floor}건 이상 누적 전 파라미터 조정 보류)"]
    mfe = summary.get("avg_mfe_pct")
    mae = summary.get("avg_mae_pct")
    giveback = summary.get("avg_giveback_pct")
    capture = summary.get("avg_capture_ratio")
    mfe_txt = f"{float(mfe):+.2f}%" if mfe is not None else "-"
    mae_txt = f"{float(mae):+.2f}%" if mae is not None else "-"
    gb_txt = f"{float(giveback):.2f}%p" if giveback is not None else "-"
    cap_txt = f"{float(capture) * 100.0:.1f}%" if capture is not None else "-"
    lines = [
        f"* 트레일링 청산: {count}건 (표본 기준 {floor}건 충족)",
        f"* 평균 MFE: {mfe_txt} / 평균 MAE: {mae_txt}",
        f"* 평균 수익 반납: {gb_txt} / 평균 MFE 포획률: {cap_txt}",
    ]
    regimes = summary.get("by_regime") or {}
    if isinstance(regimes, dict) and regimes:
        bits = []
        for name, row in regimes.items():
            if not isinstance(row, dict):
                continue
            cap = row.get("avg_capture_ratio")
            cap_s = f"{float(cap) * 100.0:.1f}%" if cap is not None else "-"
            bits.append(f"{name} {row.get('count', 0)}건(포획 {cap_s})")
        if bits:
            lines.append("- 국면별: " + " / ".join(bits))
    cap_v = float(capture) if capture is not None else None
    gb_v = float(giveback) if giveback is not None else None
    if cap_v is not None and gb_v is not None and cap_v < 0.45 and gb_v >= 2.0:
        hint = "수익 반납 비중 높음 -> trail_k 축소 또는 이익구간 타이트화 검토 대상"
    elif cap_v is not None and cap_v >= 0.75:
        hint = "보수적 조기 청산 가능성 -> confirm_sec / trail_k 완화 검토 대상"
    else:
        hint = "수익 보존·이탈 균형 양호"
    lines.append(f"> 진단: {hint} (자동 파라미터 변경 없음, 관측 유지)")
    return lines


def attach_mfe_mae(review: TradeReview) -> int:
    """구조화 트레일링 JSONL을 우선하고, 없으면 청산 사유 정규식으로 채운다."""
    structured: dict[tuple[str, str], dict] = {}
    for row in _trailing_outcome_rows(None):
        code = str(row.get("code") or "").strip()
        day = str(row.get("ts") or "")[:10]
        if code and day:
            structured[(code, day)] = row
    n = 0
    for t in review.trips:
        day = t.exit_time.strftime("%Y-%m-%d") if t.exit_time else ""
        row = structured.get((str(t.code or "").strip(), day))
        mfe = _safe_float(row.get("mfe_pct")) if row else None
        mae = _safe_float(row.get("mae_pct")) if row else None
        if mfe is None:
            mfe = parse_mfe_pct(t.exit_reason)
        if mae is None:
            mae = parse_mae_pct(t.exit_reason)
        if mfe is not None:
            t.mfe_pct = mfe
        if mae is not None:
            t.mae_pct = mae
        t.pre_tp1_armed = parse_pre_tp1_armed(t.exit_reason)
        if mfe is not None or mae is not None:
            n += 1
    return n


@dataclass
class MfeMaeStats:
    n: int = 0
    avg_mfe: float = 0.0
    avg_mae: float = 0.0
    avg_capture_pct: float = 0.0  # 평균 포획률 × 100
    pre_tp1_armed: int = 0
    pre_tp1_giveback: int = 0  # TP1 직전 되돌림 후 손실 청산


def mfe_mae_stats(trips: list[RoundTrip], *, cfg: dict | None = None) -> MfeMaeStats | None:
    """MFE가 기록된 청산 건 집계. 없으면 None."""
    from utils.settings import get_exit_policy

    rows = []
    for t in trips:
        mfe = t.mfe_pct if t.mfe_pct is not None else parse_mfe_pct(t.exit_reason)
        mae = t.mae_pct if t.mae_pct is not None else parse_mae_pct(t.exit_reason)
        armed = t.pre_tp1_armed or parse_pre_tp1_armed(t.exit_reason)
        if mfe is None and mae is None and not armed:
            continue
        rows.append((t, mfe, mae, armed))
    if not rows:
        return None
    ep = cfg if cfg is not None else get_exit_policy()
    try:
        tp1_floor = float(ep.get("tp1_min_pct", 3.0))
    except (TypeError, ValueError):
        tp1_floor = 3.0
    try:
        trigger = float(ep.get("pre_tp1_trigger_ratio", 0.8))
    except (TypeError, ValueError):
        trigger = 0.8
    threshold = tp1_floor * trigger
    mfes = [m for _, m, _, _ in rows if m is not None]
    maes = [a for _, _, a, _ in rows if a is not None]
    caps = []
    giveback = 0
    armed_n = 0
    for t, mfe, _mae, armed in rows:
        if armed:
            armed_n += 1
        if mfe is not None:
            from trading.auto_stop import capture_ratio as _cap

            caps.append(_cap(t.pnl_pct, mfe) * 100.0)
            if mfe + 1e-9 >= threshold and t.pnl_pct < 0:
                giveback += 1
    return MfeMaeStats(
        n=len(rows),
        avg_mfe=(sum(mfes) / len(mfes)) if mfes else 0.0,
        avg_mae=(sum(maes) / len(maes)) if maes else 0.0,
        avg_capture_pct=(sum(caps) / len(caps)) if caps else 0.0,
        pre_tp1_armed=armed_n,
        pre_tp1_giveback=giveback,
    )


def summarize_deferred_sell_outcomes(
    records: list[dict] | None = None,
    close_prices: dict[str, float] | None = None,
    *,
    days: int = 1,
) -> dict:
    """유예매도 판정 집계 — counts + 상태별 평균 close_vs_plan_pct.

    close_prices 가 있으면 종목별 종가로 close_vs_plan_pct 를 재계산해 덮어쓴다.
    """
    from trading.deferred_sell import load_defer_outcomes

    rows = list(records) if records is not None else load_defer_outcomes(days=days)
    if close_prices:
        enriched = []
        for r in rows:
            row = dict(r)
            code = str(row.get("code") or "")
            plan = float(row.get("plan_ref_price") or 0)
            close = float(close_prices.get(code) or row.get("close_price") or 0)
            if plan > 0 and close > 0:
                row["close_price"] = close
                row["close_vs_plan_pct"] = round((close - plan) / plan * 100.0, 4)
            enriched.append(row)
        rows = enriched

    def _bucket(status: str) -> list[dict]:
        aliases = {
            "executed": ("executed",),
            "escalated_sell": ("escalated_sell", "escalated_drop"),
            "invalidated_rebound": ("invalidated_rebound",),
            "budget_deferred": ("budget_deferred",),
        }
        keys = aliases.get(status, (status,))
        return [r for r in rows if str(r.get("status") or "") in keys]

    def _avg_cvp(bucket: list[dict]) -> float | None:
        vals = []
        for r in bucket:
            v = r.get("close_vs_plan_pct")
            if v is None:
                continue
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                continue
        return round(sum(vals) / len(vals), 2) if vals else None

    executed = _bucket("executed")
    escalated = _bucket("escalated_sell")
    rebound = _bucket("invalidated_rebound")
    budget = _bucket("budget_deferred")
    return {
        "total": len(rows),
        "executed": len(executed),
        "escalated_sell": len(escalated),
        "invalidated_rebound": len(rebound),
        "budget_deferred": len(budget),
        "avg_close_vs_plan": {
            "executed": _avg_cvp(executed),
            "escalated_sell": _avg_cvp(escalated),
            "invalidated_rebound": _avg_cvp(rebound),
            "budget_deferred": _avg_cvp(budget),
        },
        "records": rows,
    }


def format_deferred_sell_review_block(
    summary: dict | None = None,
    *,
    days: int = 1,
) -> list[str]:
    """[유예매도 및 매도비중 한도 복기] 텔레그램 블록. 이벤트 0건이면 빈 리스트."""
    summary = summary if summary is not None else summarize_deferred_sell_outcomes(days=days)
    if int(summary.get("total") or 0) <= 0:
        return []
    av = summary.get("avg_close_vs_plan") or {}
    esc_avg = av.get("escalated_sell")
    reb_avg = av.get("invalidated_rebound")
    bud_avg = av.get("budget_deferred")
    lines = [
        "====================",
        "[1] 유예매도 및 매도비중 한도 복기",
        (
            f"* 전체 이벤트: {summary['total']}건 "
            f"(유예후실행 {summary['executed']} / 긴급매도전환 {summary['escalated_sell']} / "
            f"반등유예취소 {summary['invalidated_rebound']} / "
            f"매도한도초과보류 {summary['budget_deferred']})"
        ),
        (
            f"- 긴급매도 전환(P0): {summary['escalated_sell']}건"
            + (
                f" (매도한도 우회 체결 {summary['escalated_sell']}건"
                + (f", 평균 계획가 대비 {esc_avg:+.1f}%)" if esc_avg is not None else ")")
            )
        ),
        (
            f"- 반등으로 유예 취소: {summary['invalidated_rebound']}건"
            + (f" (종가 기준 계획가 대비 {reb_avg:+.1f}% 회복)" if reb_avg is not None else "")
        ),
        (
            f"- 매도한도 초과 보류: {summary['budget_deferred']}건"
            + (f" (종가 기준 계획가 대비 {bud_avg:+.1f}%)" if bud_avg is not None else "")
            + " — 예수금 부족이 아니라 회차 매도비중 상한 초과"
        ),
    ]
    tips = []
    if summary["invalidated_rebound"] and reb_avg is not None and reb_avg > 0:
        tips.append("반등 시 유예 취소로 불필요 매도 방지")
    if summary["escalated_sell"]:
        tips.append("긴급(손절) 매도가 한도를 우회해 추가 하락 차단")
    if summary["budget_deferred"] and bud_avg is not None and bud_avg < 0:
        tips.append("한도 보류 후 추가 하락 — 매도비중 상한·우선순위 재검토")
    lines.append("> 요약: " + (", ".join(tips) if tips else "유예매도 판정 집계"))
    lines.append("====================")
    return lines


def summarize_buy_followup_outcomes(
    records: list[dict] | None = None,
    *,
    days: int = 1,
) -> dict:
    """매수 미체결 추격정정 판정 집계."""
    from trading.buy_followup import load_buy_followup_outcomes

    rows = list(records) if records is not None else load_buy_followup_outcomes(days=days)

    def _count(*statuses: str) -> int:
        return sum(1 for r in rows if str(r.get("status") or "") in statuses)

    amended = [r for r in rows if str(r.get("status") or "") == "amended"]
    cancelled = _count(
        "cancelled_stale", "cancelled_rr", "cancelled_vwap", "cancelled_safety", "cancelled"
    )
    chase_vals = []
    rr_vals = []
    for r in amended:
        try:
            if r.get("chase_pct") is not None:
                chase_vals.append(float(r["chase_pct"]))
        except (TypeError, ValueError):
            pass
        try:
            if r.get("effective_rr") is not None:
                rr_vals.append(float(r["effective_rr"]))
        except (TypeError, ValueError):
            pass
    blocked = 0.0
    for r in rows:
        try:
            blocked += float(r.get("blocked_notional") or 0)
        except (TypeError, ValueError):
            pass
    return {
        "total": len(rows),
        "amended": len(amended),
        "cancelled": cancelled,
        "cancelled_stale": _count("cancelled_stale"),
        "cancelled_rr": _count("cancelled_rr"),
        "cancelled_vwap": _count("cancelled_vwap"),
        "cancelled_safety": _count("cancelled_safety"),
        "filled": _count("filled"),
        "exhausted": _count("exhausted"),
        "avg_chase_pct": round(sum(chase_vals) / len(chase_vals), 2) if chase_vals else None,
        "avg_rr": round(sum(rr_vals) / len(rr_vals), 2) if rr_vals else None,
        "blocked_notional": round(blocked, 0),
        "records": rows,
    }


def summarize_sell_followup_outcomes(
    records: list[dict] | None = None,
    *,
    days: int = 1,
) -> dict:
    """매도 미체결 재주문 판정 집계."""
    from trading.sell_followup import load_sell_followup_outcomes

    rows = list(records) if records is not None else load_sell_followup_outcomes(days=days)

    def _count(status: str) -> int:
        return sum(1 for r in rows if str(r.get("status") or "") == status)

    return {
        "total": len(rows),
        "filled": _count("filled"),
        "reordered": _count("reordered"),
        "reorder_failed": _count("reorder_failed"),
        "exhausted": _count("exhausted"),
        "session_end": _count("session_end"),
        "records": rows,
    }


def format_followup_review_block(
    *,
    days: int = 1,
    buy_summary: dict | None = None,
    sell_summary: dict | None = None,
) -> list[str]:
    """[미체결 추격·재주문 복기] — 매수 추격가드 + 매도 재주문. 이벤트 0이면 빈 리스트."""
    buy = buy_summary if buy_summary is not None else summarize_buy_followup_outcomes(days=days)
    sell = sell_summary if sell_summary is not None else summarize_sell_followup_outcomes(days=days)
    if int(buy.get("total") or 0) <= 0 and int(sell.get("total") or 0) <= 0:
        return []
    lines = [
        "====================",
        "[1] 미체결 추격·재주문 복기",
    ]
    if int(buy.get("total") or 0) > 0:
        avg_chase = buy.get("avg_chase_pct")
        avg_rr = buy.get("avg_rr")
        chase_bit = f", 평균 추격 {avg_chase:+.2f}%" if avg_chase is not None else ""
        rr_bit = f", 평균 R:R {avg_rr:.2f}" if avg_rr is not None else ""
        lines += [
            (
                f"* 매수 추격: {buy['total']}건 "
                f"(정정 {buy['amended']} / 가드취소 {buy['cancelled']} / 체결 {buy['filled']}"
                f" / 소진 {buy.get('exhausted') or 0})"
            ),
            (
                f"- 가드취소 상세: R:R {buy['cancelled_rr']} · 노후화 {buy['cancelled_stale']}"
                f" · VWAP {buy['cancelled_vwap']} · VI {buy['cancelled_safety']}"
                f"{chase_bit}{rr_bit}"
            ),
        ]
        if buy.get("blocked_notional"):
            lines.append(f"- 차단 추격 명목: {int(buy['blocked_notional']):,}원")
    if int(sell.get("total") or 0) > 0:
        lines += [
            (
                f"* 매도 재주문: {sell['total']}건 "
                f"(체결 {sell['filled']} / 재주문 {sell['reordered']}"
                f" / 실패 {sell['reorder_failed']} / 한도초과 {sell['exhausted']})"
            ),
        ]
    tips = []
    if buy.get("cancelled"):
        tips.append(f"매수 고점추격 {buy['cancelled']}건 차단")
    if sell.get("reordered"):
        tips.append(f"매도 미체결 {sell['reordered']}건 재주문")
    if sell.get("reorder_failed"):
        tips.append("매도 재주문 실패 — 수동 확인")
    lines.append("> 요약: " + (", ".join(tips) if tips else "미체결 followup 집계"))
    lines.append("====================")
    return lines


def format_mfe_mae_block(review: TradeReview) -> list[str]:
    """장마감 청산 효율 및 MFE/MAE 복기 (이모지 없음)."""
    from trading.report_format import SEP

    attach_mfe_mae(review)
    stats = mfe_mae_stats(review.trips)
    lines = [
        "====================",
        "[1] 장마감 청산 효율 및 MFE/MAE 복기",
    ]
    if stats is None:
        lines += [
            "* 청산 건수: 0건 (평균 MFE - / 평균 MAE -)",
            "* 수익 포획률: 평균 - (실현수익률 / MFE · 기록 없음)",
            "- Pre-TP1 방어 발동: 0건 (TP1 직전 되돌림 손절 0건)",
            "> 요약: auto_stop 청산 사유에 MFE/MAE 기록이 아직 없습니다",
            "====================",
        ]
        return lines
    hint = ""
    if stats.pre_tp1_giveback > 0:
        hint = (
            f" · tp1_atr_mult 하향 또는 pre_tp1_trigger_ratio 조정 권고"
            f" (되돌림 손실 {stats.pre_tp1_giveback}건)"
        )
    lines += [
        f"* 청산 건수: {stats.n}건 (평균 MFE {stats.avg_mfe:+.2f}% / 평균 MAE {stats.avg_mae:+.2f}%)",
        f"* 수익 포획률: 평균 {stats.avg_capture_pct:.1f}% (실현수익률 / MFE)",
        (
            f"- Pre-TP1 방어 발동: {stats.pre_tp1_armed}건 "
            f"(TP1 직전 되돌림 손절 {stats.pre_tp1_giveback}건)"
        ),
        f"> 요약: TP1 직전 반납 방어 적용 및 청산 효율 집계 완료{hint}",
        "====================",
    ]
    lines.append(SEP)
    return lines


def format_expectancy_block(review: TradeReview) -> list[str]:
    """스코어 구간·국면별 기대값 + 셀온 분할 청산 요약 (세후 기준)."""
    from trading.report_format import SEP, section_title
    from utils.trade_costs import format_trade_costs_report

    lines = [*section_title(1, "스코어 구간별 기대값 복기 (세후)")]
    son = [t for t in review.trips if is_sell_on_news_exit(t)]
    if son:
        avg = sum(t.pnl_pct for t in son) / len(son)
        lines.append(f"* 셀온 분할 청산: {len(son)}건 (평균 세후 방어 수익률 {avg:+.2f}%)")
    else:
        lines.append("* 셀온 분할 청산: 0건 (해당 기간 재료 소멸 청산 없음)")
    for label, stats, exp in expectancy_score_bands(review.trips):
        if exp is None:
            lines.append(f"- {label} 구간 기대값(세후): - (표본 0 · 폴백)")
            continue
        hint = " (진입 하한 상향 권고)" if exp < 0 else ""
        n = stats.n if stats else 0
        lines.append(
            f"- {label} 구간 기대값(세후): {exp:+.2f}%{hint}" + (f" · n={n}" if n else "")
        )
    regime_lines = []
    for label, stats, exp in expectancy_by_regime(review.trips):
        if exp is None:
            continue
        regime_lines.append(f"  · {label}: {exp:+.2f}% (n={stats.n})")
    if regime_lines:
        lines.append("* 시황 국면별 기대값(세후):")
        lines.extend(regime_lines)
    lines.append("> 요약: 재료 소멸 분할 청산 연동 및 구간별 세후 기대값 분석 완료")
    lines.append(SEP)
    cost_block = format_trade_costs_report(review.trips)
    if cost_block:
        lines += ["", cost_block]
    return lines


def correlation(xs: list[float], ys: list[float]) -> float | None:
    """피어슨 상관계수. 표본이 MIN_CORR_SAMPLES 미만이거나 한쪽 값이 모두 같으면 None."""
    if len(xs) < MIN_CORR_SAMPLES or len(xs) != len(ys):
        return None
    try:
        return statistics.correlation(xs, ys)
    except statistics.StatisticsError:
        return None


def correlation_strength_label(corr: float) -> str:
    """상관계수 크기·부호를 짧은 한국어 라벨로."""
    strength = abs(corr)
    if strength >= 0.7:
        return "강한 양의 상관" if corr > 0 else "강한 음의 상관"
    if strength >= 0.4:
        return "중간 양의 상관" if corr > 0 else "중간 음의 상관"
    return "낮은 상관"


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
    lines += [*section_title(1, "항목별 수익 상관계수")]
    if samples < CORR_HINT_MIN_SAMPLES:
        lines.append(f"* 데이터 부족 (n={samples}) — 아래 상관계수는 참고용으로만 활용")
    for item, (corr, n) in a.contributions.items():
        if corr is not None:
            lines.append(f"- {item}: {corr:+.2f} ({correlation_strength_label(corr)} · n={n})")
        else:
            lines.append(f"- {item}: - (n={n} · {MIN_CORR_SAMPLES}건 미만이거나 점수가 모두 같음)")
    lines.append(
        f"> 피어슨 상관계수 (-1~+1) · 전체 표본 n={samples} · "
        f"{MIN_CORR_SAMPLES}건 미만·분산 0 이면 계산 생략(-)"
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


# ---------------------------------------------------------------------------
# [11] 섹터 주도주 / 순환매
# ---------------------------------------------------------------------------

SECTOR_FIELD = "섹터"
SECTOR_LEADER_BUCKETS = (
    (80.0, 101.0, "주도 섹터(80+)"),
    (50.0, 80.0, "순환매(50-79)"),
    (0.0, 50.0, "섹터 이탈(50미만)"),
)


def _load_sector_overrides() -> dict[str, str]:
    from pathlib import Path

    from utils.file_io import load_json

    path = Path(__file__).resolve().parent.parent / "config" / "data" / "sector_map.json"
    data = load_json(path)
    ov = data.get("overrides") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in (ov or {}).items()} if isinstance(ov, dict) else {}


def resolve_trip_sector_name(trip: RoundTrip, overrides: dict[str, str] | None = None) -> str:
    """sector_map overrides → lookup_stock_meta.sector. 실패 시 빈 문자열."""
    if trip.sector_name:
        return trip.sector_name
    code = (trip.code or "").strip()
    if not code or code == UNKNOWN_CODE:
        return ""
    overrides = overrides if overrides is not None else _load_sector_overrides()
    if code in overrides:
        return overrides[code]
    try:
        from utils.stock_lookup import lookup_stock_meta

        meta = lookup_stock_meta(code) or {}
        return str(meta.get("sector") or "").strip()
    except Exception:
        return ""


def attach_sector_names(review: TradeReview) -> None:
    """복기 [11]용 업종명 부착 (sector_map + 종목 메타)."""
    overrides = _load_sector_overrides()
    for t in review.trips:
        if not t.sector_name:
            t.sector_name = resolve_trip_sector_name(t, overrides)


def _sector_bucket_label(score: float) -> str:
    for lo, hi, label in SECTOR_LEADER_BUCKETS:
        if lo <= score < hi:
            return label
    return SECTOR_LEADER_BUCKETS[-1][2]


def _sector_perf_line(label: str, trips: list[RoundTrip]) -> str:
    s = trip_stats(trips)
    if s is None:
        return f"* {label} 승률: - (표본 0)"
    return f"* {label} 승률: {s.win_rate:.0f}% (수익률 {s.avg_pct:+.1f}% · n={s.n})"


def sector_rotation_lines(review: TradeReview) -> list[str]:
    """[11] 섹터 주도주/순환매 — order_journal 섹터 점수 · sector_map 업종."""
    from trading.report_format import SEP, section_title
    from trading.trade_journal import TOTAL_FIELD

    attach_sector_names(review)
    out = [*section_title(11, "섹터 주도주/순환매 분석")]
    scored = [t for t in review.trips if SECTOR_FIELD in t.entry_scores]
    if not scored:
        return out + [
            "> 진입 근거의 섹터 점수가 없습니다 (auto buy·watch buy 점수 기록 이후 청산부터 집계).",
        ]
    out.append(f"* 섹터 점수 연결 {len(scored)}/{len(review.trips)}건 (order_journal · sector_map)")
    for lo, hi, label in SECTOR_LEADER_BUCKETS:
        bucket = [t for t in scored if lo <= t.entry_scores[SECTOR_FIELD] < hi]
        out.append(_sector_perf_line(label, bucket) if bucket else f"* {label} 승률: - (표본 0)")

    # 대장주: 같은 업종명 안에서 진입 종합 점수가 최고인 건
    by_sec: dict[str, list[RoundTrip]] = defaultdict(list)
    for t in scored:
        name = t.sector_name or "(미분류)"
        by_sec[name].append(t)
    leaders, followers = [], []
    for group in by_sec.values():
        if len(group) == 1:
            leaders.append(group[0])
            continue
        best = max(group, key=lambda x: x.entry_scores.get(TOTAL_FIELD, x.entry_scores.get(SECTOR_FIELD, 0)))
        for t in group:
            (leaders if t is best else followers).append(t)
    out += [SEP, "[섹터 내 대장주 vs 그 외]"]
    out.append(_sector_perf_line("대장주(업종 내 최고 종합)", leaders) if leaders else "* 대장주: -")
    out.append(_sector_perf_line("그 외", followers) if followers else "* 그 외: -")

    # Sector Decay: 진입 섹터 > 청산 섹터
    decay = []
    for t in scored:
        ent = t.entry_scores.get(SECTOR_FIELD)
        ex = t.exit_scores.get(SECTOR_FIELD) if t.exit_scores else None
        if ent is None or ex is None:
            continue
        if ex < ent:
            decay.append((t, float(ent) - float(ex)))
    out += [SEP, "[Sector Decay (진입→청산 섹터 점수 하락)]"]
    if not decay:
        out.append("> 청산 근거에 섹터 점수가 있는 하락 표본이 없습니다.")
        peak_drag = None
    else:
        avg_hold = sum(t.hold_days for t, _ in decay) / len(decay)
        avg_pnl = sum(t.pnl_pct for t, _ in decay) / len(decay)
        avg_drop = sum(d for _, d in decay) / len(decay)
        out.append(
            f"* 표본 {len(decay)}건 · 평균 점수하락 {avg_drop:.1f}점 · 평균 보유 {avg_hold:.1f}일 · 평균 손익 {avg_pnl:+.1f}%"
        )
        # 피크 후 청산 지연 감점 ≈ decay 표본 평균 손익 − 비decay(고섹터 유지) 평균
        strong = [t for t in scored if t.entry_scores[SECTOR_FIELD] >= 80]
        non_decay = [
            t for t in strong
            if (ex := t.exit_scores.get(SECTOR_FIELD) if t.exit_scores else None) is not None
            and ex >= t.entry_scores[SECTOR_FIELD]
        ]
        if non_decay and decay:
            peak_drag = avg_pnl - (sum(t.pnl_pct for t in non_decay) / len(non_decay))
        else:
            peak_drag = avg_pnl  # 비교군 없으면 decay 평균을 감점 대용

    xs = [t.entry_scores[SECTOR_FIELD] for t in scored]
    ys = [t.pnl_pct for t in scored]
    corr = correlation(xs, ys)
    out.append(SEP)
    if corr is None:
        out.append(f"> 섹터 점수-수익률 상관계수: - (n={len(scored)} · 표본 부족)")
    else:
        out.append(f"> 섹터 점수-수익률 상관계수: {corr:+.2f} (n={len(scored)})")
    if peak_drag is None:
        out.append("> 섹터 피크 후 청산 지연 감점: - (decay 표본 없음)")
    else:
        out.append(f"> 섹터 피크 후 청산 지연 감점: {peak_drag:+.1f}%")
    out.append(
        "> 주도=진입 섹터≥80 · 순환매=50~79 · 이탈=<50 · 대장주=같은 업종(sector_map) 내 진입 종합 최고"
        " · Decay=청산 섹터 점수 < 진입 섹터 점수"
    )
    return out


@dataclass(frozen=True)
class SkipReasonStats:
    reason_code: str
    n: int
    evaluated: int
    avg_ret_1d: float | None
    avg_ret_3d: float | None
    avg_ret_5d: float | None
    avoided_loss_n: int
    missed_upside_n: int
    verdict: str


def _ymd(raw: object) -> str:
    text = str(raw or "").strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _skip_cfg(cfg: dict | None) -> dict:
    if cfg is not None:
        base = {
            "skip_audit_enabled": True,
            "skip_audit_path": "logs/buy_skip_audit.jsonl",
            "skip_eval_horizons_days": [1, 3, 5],
            "skip_miss_threshold_pct": 2.0,
            "skip_avoid_threshold_pct": -1.5,
            "skip_min_samples_for_verdict": 5,
        }
        return {**base, **cfg}
    from utils.settings import get_trade_review_settings

    return get_trade_review_settings()


def _default_skip_price_lookup(code: str, day: str, horizon: int) -> float | None:
    """이미 기록된 signal_log 전방 수익률만 읽고, 주문 TR은 호출하지 않는다."""
    try:
        from trading.signal_log import load_signals
    except Exception:
        return None
    try:
        rows = load_signals()
    except Exception:
        return None
    key = f"ret_{horizon}d"
    for row in rows:
        if str(row.get("code") or "") != code:
            continue
        if _ymd(row.get("date") or row.get("day")) != _ymd(day):
            continue
        raw = row.get(key)
        if raw is None:
            continue
        try:
            ret = float(raw)
        except (TypeError, ValueError):
            continue
        price = row.get("price") or row.get("close")
        try:
            base = float(price)
        except (TypeError, ValueError):
            continue
        if base > 0:
            return base * (1.0 + ret / 100.0)
    return None


def summarize_buy_skip_outcomes(
    start: str,
    end: str,
    *,
    audit_path: str | None = None,
    price_lookup: Callable[[str, str, int], float | None] | None = None,
    cfg: dict | None = None,
) -> list[SkipReasonStats]:
    """스킵 감사 로그를 사유별로 +1/+3/+5거래일 사후 수익률로 집계한다."""
    conf = _skip_cfg(cfg)
    path = Path(audit_path or conf.get("skip_audit_path") or "logs/buy_skip_audit.jsonl")
    if not path.is_absolute():
        path = Path(__file__).resolve().parent.parent / path
    if not path.exists():
        return []
    start_ymd, end_ymd = _ymd(start), _ymd(end)
    horizons = [int(h) for h in (conf.get("skip_eval_horizons_days") or [1, 3, 5])]
    miss_cut = float(conf.get("skip_miss_threshold_pct", 2.0))
    avoid_cut = float(conf.get("skip_avoid_threshold_pct", -1.5))
    min_n = int(conf.get("skip_min_samples_for_verdict", 5))
    lookup = price_lookup or _default_skip_price_lookup

    chosen: dict[tuple[str, str, str], dict] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        print(f"[WARN] buy skip audit read failed: {exc}", flush=True)
        return []
    for line in lines:
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError:
            print("[WARN] buy skip audit malformed line skipped", flush=True)
            continue
        if not isinstance(row, dict):
            print("[WARN] buy skip audit non-object line skipped", flush=True)
            continue
        day = _ymd(row.get("date"))
        code = str(row.get("code") or "").strip()
        reason = str(row.get("reason_code") or "").strip() or "UNKNOWN"
        try:
            ref = float(row.get("ref_price"))
        except (TypeError, ValueError):
            print("[WARN] buy skip audit ref_price invalid", flush=True)
            continue
        if not day or not code or ref <= 0:
            print("[WARN] buy skip audit row skipped", flush=True)
            continue
        if start_ymd and day < start_ymd:
            continue
        if end_ymd and day > end_ymd:
            continue
        key = (day, code, reason)
        prev = chosen.get(key)
        stamp = str(row.get("date") or "")
        if prev is None or stamp < str(prev.get("date") or ""):
            chosen[key] = {**row, "_day": day, "_code": code, "_reason": reason, "_ref": ref}

    buckets: dict[str, dict] = {}
    for row in chosen.values():
        reason = row["_reason"]
        bucket = buckets.setdefault(
            reason,
            {"n": 0, "evaluated": 0, "rets": {h: [] for h in horizons}, "avoid": 0, "miss": 0, "primary": []},
        )
        bucket["n"] += 1
        fwd: dict[int, float | None] = {}
        for horizon in horizons:
            try:
                close = lookup(row["_code"], row["_day"], horizon)
            except Exception:
                close = None
            if close is None:
                fwd[horizon] = None
                continue
            try:
                px = float(close)
            except (TypeError, ValueError):
                fwd[horizon] = None
                continue
            if px <= 0:
                fwd[horizon] = None
                continue
            ret = (px - row["_ref"]) / row["_ref"] * 100.0
            fwd[horizon] = ret
            bucket["rets"][horizon].append(ret)
        primary = None
        for horizon in (3, 1, 5):
            if fwd.get(horizon) is not None:
                primary = fwd[horizon]
                break
        if primary is None:
            continue
        bucket["evaluated"] += 1
        bucket["primary"].append(primary)
        if primary <= avoid_cut:
            bucket["avoid"] += 1
        if primary >= miss_cut:
            bucket["miss"] += 1

    out: list[SkipReasonStats] = []
    for reason, bucket in buckets.items():
        avgs = {}
        for horizon in (1, 3, 5):
            vals = bucket["rets"].get(horizon) or []
            avgs[horizon] = round(sum(vals) / len(vals), 2) if vals else None
        evaluated = int(bucket["evaluated"])
        primary_vals = bucket["primary"]
        avg_primary = (sum(primary_vals) / len(primary_vals)) if primary_vals else None
        if evaluated < min_n:
            verdict = "표본부족"
        elif (
            bucket["miss"] > bucket["avoid"] * 1.5
            and avg_primary is not None
            and avg_primary > 0.5
        ):
            verdict = "과잉차단의심"
        elif bucket["avoid"] >= bucket["miss"] and avg_primary is not None and avg_primary <= 0.0:
            verdict = "방어우수"
        else:
            verdict = "균형"
        out.append(
            SkipReasonStats(
                reason_code=reason,
                n=int(bucket["n"]),
                evaluated=evaluated,
                avg_ret_1d=avgs.get(1),
                avg_ret_3d=avgs.get(3),
                avg_ret_5d=avgs.get(5),
                avoided_loss_n=int(bucket["avoid"]),
                missed_upside_n=int(bucket["miss"]),
                verdict=verdict,
            )
        )
    out.sort(key=lambda item: (-item.n, item.reason_code))
    return out


def format_buy_skip_review_block(
    stats: list[SkipReasonStats],
    *,
    start: str = "",
    end: str = "",
) -> list[str]:
    """이모지 없는 매수 스킵 기회비용 복기 블록."""
    from trading.report_format import SEP

    if not stats:
        return []
    deduped = sum(item.n for item in stats)
    evaluated = sum(item.evaluated for item in stats)
    span = f"{_ymd(start) or start} ~ {_ymd(end) or end}".strip(" ~")
    lines = [
        SEP,
        "[9] 매수 스킵 기회비용 복기 (사유별 사후 수익률)",
        f"* 분석 구간: {span} (중복제거 {deduped}건, 평가완료 {evaluated}건)",
    ]
    hints: list[str] = []
    for item in stats:
        bits = []
        for label, value in (("+1d", item.avg_ret_1d), ("+3d", item.avg_ret_3d), ("+5d", item.avg_ret_5d)):
            if value is not None:
                bits.append(f"{label} {value:+.1f}%")
        avg_txt = " / ".join(bits) if bits else "사후가 없음"
        if item.verdict == "표본부족":
            detail = f"{item.n}건 (평균 {avg_txt}, 표본부족)"
        else:
            detail = (
                f"{item.n}건 (평균 {avg_txt}, 회피 {item.avoided_loss_n} / 놓침 {item.missed_upside_n}"
                f" -> {item.verdict})"
            )
        lines.append(f"- {item.reason_code}: {detail}")
        if item.verdict == "과잉차단의심":
            hints.append(f"{item.reason_code} 완화 검토 권장")
        elif item.verdict == "방어우수":
            hints.append(f"{item.reason_code} 현행 유지")
    lines.append("> 판정: " + (", ".join(hints) if hints else "사유별 표본을 더 모은 뒤 가드를 조정"))
    lines.append(SEP)
    return lines


def format_review_report(review: TradeReview, signals: list[dict], *, returns_note: str = "") -> str:
    from trading.report_format import SEP, section_title
    from trading.signal_log import BUY_DECISION_SOURCES, HORIZONS, SCORE_SOURCES, SELL_DECISION_SOURCES, SOURCE_LABELS
    from trading.trade_journal import strategy_label
    from utils.trade_log_paths import mode_label_from_tag

    days = (review.end - review.start).days + 1
    defer_block = format_deferred_sell_review_block(days=max(1, days))
    followup_block = format_followup_review_block(days=max(1, days))
    lines = [
        *format_mfe_mae_block(review),
        "",
    ]
    try:
        conf = _skip_cfg(None)
        trail_days = int(conf.get("trailing_review_days", 14))
        min_samples = int(conf.get("min_review_samples", 5))
        lines += [*format_trailing_review_block(summarize_trailing_outcomes(trail_days), min_samples=min_samples), ""]
    except Exception as exc:
        print(f"[WARN] trailing review skipped: {exc}", flush=True)
    lines += [
        *format_expectancy_block(review),
        "",
        *format_score_analysis(review),
        "",
    ]
    if defer_block:
        lines += [*defer_block, ""]
    if followup_block:
        lines += [*followup_block, ""]
    try:
        skip_cfg = _skip_cfg(None)
        if skip_cfg.get("skip_audit_enabled", True):
            start_s = review.start.strftime("%Y%m%d")
            end_s = review.end.strftime("%Y%m%d")
            skip_stats = summarize_buy_skip_outcomes(start_s, end_s, cfg=skip_cfg)
            skip_block = format_buy_skip_review_block(skip_stats, start=start_s, end=end_s)
            if skip_block:
                lines += [*skip_block, ""]
    except Exception as exc:
        print(f"[WARN] buy skip review skipped: {exc}", flush=True)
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
        ]
        try:
            from utils.trade_costs import format_costs_summary_header

            lines += format_costs_summary_header()
        except Exception:
            lines.append("* 적용 비용 기준: 매수/매도 수수료 · 증권거래세 반영")
        lines.append("> 손익은 매수/매도 수수료 및 증권거래세 반영 세후 기준")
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
        lines += [SEP, "[청산 사유별] (청산 방식별 승률·수익률·보유 기간)"]
        for idx, (name, trips) in enumerate(sorted(groups.items(), key=lambda kv: -len(kv[1])), 1):
            lines.append(exit_category_line(idx, name, trips))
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
        lines.append(coverage_line(review))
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
    if review.latency_min_score is None:
        attach_entry_latency(review, signals)
    lines += ["", *entry_latency_lines(review)]
    if review.trips and not review.hold_eff_checked:
        attach_holding_efficiency(review, None)
    lines += ["", *holding_efficiency_lines(review)]
    lines += ["", *sector_rotation_lines(review)]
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
    """[4] 타사 계좌 추이 (watch real) — jsonl 장중 스냅샷 우선, CSV real_eval fallback."""
    from trading.report_format import section_title
    from trading.signal_log import HORIZONS

    out = [*section_title(4, "타사 계좌 추이 (watch real)")]
    jsonl_lines = _external_trend_from_jsonl()
    if jsonl_lines:
        out.extend(jsonl_lines)
    rows = [r for r in recent if r.get("source") == "real_eval" and r.get("account")]
    if not rows and not jsonl_lines:
        return out + ["* 기록 없음 (watch real {계좌} 실행 · 장중 정기 점검 · external_snapshots.jsonl)"]
    if not rows:
        return out
    if jsonl_lines:
        out.append("- CSV real_eval (일 1회, 이후 수익률용)")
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


def _external_trend_from_jsonl(*, days: int = 30) -> list[str]:
    """external_snapshots.jsonl 기준 계좌별 일별 가중 PnL 추이 + 당일 펄스/AI 요약."""
    try:
        from trading.external_review_log import read_advisor, read_pulses, read_snapshots
    except Exception:
        return []
    snaps = read_snapshots(days=days)
    if not snaps:
        return []
    lines: list[str] = ["- 장중 jsonl (external_snapshots)"]
    accounts = sorted({str(r.get("account") or "") for r in snaps if r.get("account")})
    for account in accounts:
        acc = [r for r in snaps if r.get("account") == account]
        day_set = sorted({str(r.get("date") or r.get("ts", "")[:10]) for r in acc if r.get("date") or r.get("ts")})
        if not day_set:
            continue

        def weighted(day: str) -> float | None:
            day_rows = [r for r in acc if (r.get("date") or str(r.get("ts") or "")[:10]) == day]
            # 종목당 해당일 마지막 스냅샷
            by_code: dict[str, dict] = {}
            for r in sorted(day_rows, key=lambda x: str(x.get("ts") or "")):
                if r.get("code"):
                    by_code[str(r["code"])] = r
            pairs = []
            for r in by_code.values():
                w, p = to_float(r.get("weight"), None), to_float(r.get("pnl_pct"), None)
                if w is not None and p is not None:
                    pairs.append((w, p))
            total = sum(w for w, _ in pairs)
            return sum(w * p for w, p in pairs) / total if total else None

        first, last = weighted(day_set[0]), weighted(day_set[-1])
        last_day_rows = [
            r for r in acc if (r.get("date") or str(r.get("ts") or "")[:10]) == day_set[-1]
        ]
        by_code: dict[str, dict] = {}
        for r in sorted(last_day_rows, key=lambda x: str(x.get("ts") or "")):
            if r.get("code"):
                by_code[str(r["code"])] = r
        n_codes = len(by_code)
        trend = (
            f"{_day({'date': day_set[0]})} {first:+.1f}% → {_day({'date': day_set[-1]})} {last:+.1f}%"
            if first is not None and last is not None
            else "-"
        )
        lines.append(
            f"* {account}: {trend} (jsonl {len(day_set)}일 · 최근 {n_codes}종목 · 스냅샷 {len(acc)}행)"
        )
        if by_code:
            worst = min(by_code.values(), key=lambda r: to_float(r.get("pnl_pct"), 0.0))
            if to_float(worst.get("pnl_pct"), None) is not None:
                act = f" · {worst.get('action')}" if worst.get("action") else ""
                lines.append(
                    f" - 최대 손실: {worst.get('name')} {to_float(worst['pnl_pct']):+.1f}%"
                    f" (비중 {to_float(worst.get('weight')):.1f}%{act})"
                )
        pulses = read_pulses(days=min(days, 7), account=account, limit=20)
        if pulses:
            n_alerts = sum(len(r.get("alerts") or []) for r in pulses)
            lines.append(f" - 최근 펄스: {n_alerts}건 / {len(pulses)}회")
        advisors = read_advisor(days=min(days, 7), account=account)
        if advisors:
            last_adv = advisors[-1]
            bullets = list(last_adv.get("bullets") or [])[:1]
            skip = last_adv.get("skipped") or ""
            tip = bullets[0] if bullets else (skip or "기록")
            lines.append(f" - 최근 AI: {tip}")
    return lines


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _latency_perf(trips: list[RoundTrip]) -> str:
    """구간 성과 + 평균 Score Drift · 진입가 괴리."""
    drift = _mean([t.latency.score_drift for t in trips if t.latency.score_drift is not None])
    price = _mean([p for t in trips if (p := t.price_drift_pct) is not None])
    extra = (f" · Drift {drift:+.1f}점" if drift is not None else "") + (f" · 진입가 괴리 {price:+.2f}%" if price is not None else "")
    return _group_perf(trips) + extra


def _drift_label(drift: float | None) -> str:
    if drift is None:
        return ""
    if drift >= DRIFT_FLAT_PTS:
        return f"상승 (+{DRIFT_FLAT_PTS}점 이상)"
    if drift <= -DRIFT_FLAT_PTS:
        return f"하락 (-{DRIFT_FLAT_PTS}점 이하)"
    return f"유지 (±{DRIFT_FLAT_PTS}점 미만)"


def _verdict(name: str, bad: list[RoundTrip], good: list[RoundTrip]) -> tuple[float, str, str] | None:
    """(그 외 평균 − 해당 평균 %p, 이름, 문장). 한쪽이라도 비면 None."""
    if not bad or not good:
        return None
    bad_avg, good_avg = trip_stats(bad).avg_pct, trip_stats(good).avg_pct
    return good_avg - bad_avg, name, f"{name} {bad_avg:+.2f}% (n={len(bad)}) vs 그 외 {good_avg:+.2f}% (n={len(good)})"


def _entry_time_bucket(dt: datetime) -> str:
    h = dt.hour
    if h < 10:
        return "09시대"
    if h < 11:
        return "10시대"
    if h < 14:
        return "11~13시"
    return "14시 이후"


def _hold_duration_bucket(sec: float) -> str:
    if sec <= 3600:
        return "1시간 이내"
    if sec <= 86400:
        return "1일 이내"
    if sec <= 86400 * 3:
        return "3일 이내"
    if sec >= 86400 * 7:
        return "7일 이상"
    return "3~7일"


def _fmt_holding(sec: float) -> str:
    if sec < 3600:
        return f"{sec / 60:.0f}분"
    if sec < 86400:
        return f"{sec / 3600:.1f}시간"
    return f"{sec / 86400:.1f}일"


def _peak_return_pct(entry: int, peak: int) -> float:
    return (peak / entry - 1) * 100 if entry > 0 else 0.0


def _profit_retention(realized_pct: float, peak_pct: float) -> float | None:
    if peak_pct < MIN_RETENTION_PEAK_PCT:
        return None
    return max(-999.0, min(999.0, realized_pct / peak_pct * 100))


def _daily_high_in_range(rows: list[dict], start_d: str, end_d: str) -> int:
    high = 0
    for r in rows:
        d = str(r.get("date", r.get("dt", ""))).replace("-", "")[:8]
        if start_d <= d <= end_d:
            high = max(high, int(float(r.get("high") or r.get("stck_hgpr") or 0)))
    return high


def attach_holding_efficiency(review: TradeReview, host: str | None) -> int:
    """청산 건마다 보유 시간·정점 대비 보존율. host 있으면 ka10081 일봉 고가로 정점."""
    import time as _time

    from api.ka10081 import fetch_daily_candles

    candle_cache: dict[str, list[dict]] = {}
    if host:
        codes: list[str] = []
        for t in sorted(review.trips, key=lambda x: x.exit_time, reverse=True):
            if t.code and t.code != UNKNOWN_CODE and t.code not in codes:
                codes.append(t.code)
            if len(codes) >= HOLD_EFF_MAX_CODES:
                break
        for code in codes:
            try:
                candle_cache[code] = fetch_daily_candles(host, code, 80)
                _time.sleep(0.25)
            except Exception as exc:
                print(f"[review] {code} 일봉(보존율) 조회 실패: {exc}", flush=True)

    linked = 0
    for t in review.trips:
        entry_clock = t.entry_order_time or t.entry_time
        hold_sec = max(0.0, (t.exit_time - entry_clock).total_seconds())
        note = "로그인 없음·체결가"
        high = max(t.entry_price, t.exit_price)
        if host and t.code and t.code != UNKNOWN_CODE:
            rows = candle_cache.get(t.code)
            if rows is None and len(candle_cache) < HOLD_EFF_MAX_CODES:
                try:
                    rows = fetch_daily_candles(host, t.code, 80)
                    candle_cache[t.code] = rows
                    _time.sleep(0.25)
                except Exception:
                    rows = None
            if rows:
                start_d, end_d = entry_clock.strftime("%Y%m%d"), t.exit_time.strftime("%Y%m%d")
                period_high = _daily_high_in_range(rows, start_d, end_d)
                if period_high > 0:
                    high = max(high, period_high)
                    note = "보유 구간 일봉 고가"
                else:
                    note = "일봉 없음·체결가"
            else:
                note = "조회 실패·체결가"
        peak_pct = _peak_return_pct(t.entry_price, high)
        retention = _profit_retention(t.pnl_pct, peak_pct)
        t.hold_eff = HoldEfficiency(entry_clock, hold_sec, peak_pct, retention, note)
        linked += 1
    review.hold_eff_checked = True
    return linked


def _holding_perf_table(title: str, trips: list[RoundTrip], bucket_fn) -> list[str]:
    from trading.report_format import SEP

    order = ["09시대", "10시대", "11~13시", "14시 이후"] if bucket_fn is _entry_time_bucket else [
        "1시간 이내",
        "1일 이내",
        "3일 이내",
        "3~7일",
        "7일 이상",
    ]
    seen: dict[str, list[RoundTrip]] = defaultdict(list)
    for t in trips:
        if t.hold_eff is None:
            continue
        key = bucket_fn(t.hold_eff.entry_clock) if bucket_fn is _entry_time_bucket else bucket_fn(t.hold_eff.hold_sec)
        seen[key].append(t)
    lines = [SEP, f"[{title}]", "| 구간 | n | 승률 | 평균 수익률 |", "| --- | ---: | ---: | ---: |"]
    for label in order:
        bucket = seen.get(label, [])
        s = trip_stats(bucket)
        if s is None:
            lines.append(f"| {label} | 0 | - | - |")
        else:
            lines.append(f"| {label} | {s.n} | {s.win_rate:.0f}% | {s.avg_pct:+.2f}% |")
    for label in sorted(k for k in seen if k not in order):
        s = trip_stats(seen[label])
        if s:
            lines.append(f"| {label} | {s.n} | {s.win_rate:.0f}% | {s.avg_pct:+.2f}% |")
    return lines


def holding_efficiency_lines(review: TradeReview) -> list[str]:
    """[7] 진입 시각대·보유 기간·수익 보존율."""
    from trading.report_format import SEP, section_title

    out = [*section_title(7, "진입 시각 및 보유 효율 (order_journal × 체결 CSV)")]
    if not review.trips:
        return out + ["> 기간 안에 청산된 매매가 없습니다."]
    linked = [t for t in review.trips if t.hold_eff is not None]
    journal_n = sum(1 for t in linked if t.entry_order_time is not None)
    hold_secs = [t.hold_eff.hold_sec for t in linked if t.hold_eff]
    med_hold = statistics.median(hold_secs) if hold_secs else 0.0
    out.append(
        f"* 청산 {len(review.trips)}건 중 분석 {len(linked)}건 · 진입 시각=주문 근거 {journal_n}건 / 체결 시각 {len(linked) - journal_n}건"
        f" · 보유 중앙값 {_fmt_holding(med_hold)}"
    )
    if not review.hold_eff_checked:
        out.append("> 로그인 후 복기하면 ka10081 일봉으로 보유 구간 고가·보존율을 계산합니다.")
    out += _holding_perf_table("진입 시각대별", linked, _entry_time_bucket)
    out += _holding_perf_table("보유 기간별", linked, _hold_duration_bucket)
    ret_rows = [t for t in linked if t.hold_eff and t.hold_eff.profit_retention_pct is not None]
    out += [SEP, "[수익 보존율 (Profit Retention)]", "| 지표 | 값 |", "| --- | --- |"]
    if not ret_rows:
        out.append("| 평균 보존율 | - (정점 수익 미달 또는 데이터 없음) |")
    else:
        avg_ret = sum(t.hold_eff.profit_retention_pct for t in ret_rows) / len(ret_rows)
        avg_peak = sum(t.hold_eff.peak_return_pct or 0 for t in ret_rows) / len(ret_rows)
        avg_real = sum(t.pnl_pct for t in ret_rows) / len(ret_rows)
        out += [
            f"| 표본 | {len(ret_rows)}건 |",
            f"| 보유 중 정점 수익률(평균) | {avg_peak:+.2f}% |",
            f"| 실현 수익률(평균) | {avg_real:+.2f}% |",
            f"| 보존율(실현÷정점×100) | {avg_ret:.0f}% |",
        ]
    by_entry = defaultdict(list)
    for t in ret_rows:
        by_entry[_entry_time_bucket(t.hold_eff.entry_clock)].append(t)
    if by_entry:
        out.append(SEP)
        out.append("[시각대별 평균 보존율]")
        out.append("| 시각대 | n | 보존율 |")
        out.append("| --- | ---: | ---: |")
        for label in ("09시대", "10시대", "11~13시", "14시 이후"):
            rows = by_entry.get(label, [])
            if not rows:
                continue
            avg = sum(r.hold_eff.profit_retention_pct for r in rows) / len(rows)
            out.append(f"| {label} | {len(rows)} | {avg:.0f}% |")
    out.append(
        "> 보유 = order_journal 일시(없으면 매수 체결) ~ 매도 체결 · 보존율 = 실현 수익률 ÷ 보유 구간 최대 수익률 × 100"
    )
    return out


def entry_latency_lines(review: TradeReview) -> list[str]:
    """[5] 진입 지연 분석 — 지연 구간별 · Score Drift 구간별 · 진입가 괴리(추격 매수) 성과 + 지연-수익률 상관계수."""
    from trading.report_format import SEP, section_title

    out = [*section_title(5, "진입 지연 분석 (신호 → 주문 · signal_log × order_journal)")]
    if not review.trips:
        return out + ["> 기간 안에 청산된 매매가 없습니다."]
    min_score = review.latency_min_score
    linked = [t for t in review.trips if t.latency is not None]
    journal = sum(1 for t in linked if t.latency.order_basis == ORDER_BASIS_JOURNAL)
    out.append(
        f"* 연결: {len(linked)}/{len(review.trips)}건 (신호 없는 진입 {len(review.trips) - len(linked)}건)"
        + (f" · 주문 시각 = 주문 근거 {journal}건 / 체결 시각 {len(linked) - journal}건" if linked else "")
    )
    basis = (
        f"> 신호 = 같은 날 주문 전 매수 기준 {min_score}점(auto buy min_score) 이상을 처음 기록한 signal_log 행"
        f" · 주문 = order_journal 일시 (없으면 체결 시각) · 신호 시각 분 단위 기록은 최대 59초 오차"
    )
    if not linked:
        return out + ["> 연결된 진입이 없습니다 — 매수 기준 이상 신호(recmtotal · watch · auto buy) 뒤의 매수가 쌓이면 집계됩니다.", basis]
    lat_sec = sorted(t.latency.latency_sec for t in linked)
    drift = _mean([d for t in linked if (d := t.latency.score_drift) is not None])
    price = _mean([p for t in linked if (p := t.price_drift_pct) is not None])
    corr = correlation([t.latency.latency_sec / 60 for t in linked], [t.pnl_pct for t in linked])
    out += [
        f"* 지연 중앙값 {statistics.median(lat_sec) / 60:.1f}분 (최대 {lat_sec[-1] / 60:.1f}분)"
        + (f" · 평균 Score Drift {drift:+.1f}점" if drift is not None else "")
        + (f" · 평균 진입가 괴리 {price:+.2f}%" if price is not None else ""),
        f"* 지연 시간-수익률 상관계수: {corr:+.2f} (n={len(linked)} · 음수 = 늦게 들어갈수록 수익률 하락, Alpha Decay)"
        if corr is not None else f"* 지연 시간-수익률 상관계수: - (n={len(linked)} · {MIN_CORR_SAMPLES}건 미만이거나 값이 모두 같음)",
        SEP, "[지연 구간별]",
    ]
    for _, _, label in LATENCY_BUCKETS:
        trips = [t for t in linked if latency_bucket(t.latency.latency_sec) == label]
        if trips:
            out.append(f"- {label}: {_latency_perf(trips)}")
    out += [SEP, "[Score Drift 구간별] (주문 시점 점수 − 신호 시점 점수)"]
    for label in (_drift_label(DRIFT_FLAT_PTS), _drift_label(0), _drift_label(-DRIFT_FLAT_PTS)):
        trips = [t for t in linked if _drift_label(t.latency.score_drift) == label]
        if trips:
            out.append(f"- {label}: {_latency_perf(trips)}")
    chase = [t for t in linked if (p := t.price_drift_pct) is not None and p >= CHASE_PCT]
    calm = [t for t in linked if (p := t.price_drift_pct) is not None and p < CHASE_PCT]
    out += [SEP, "[진입가 괴리] (신호 시점 가격 대비 진입가)"]
    if chase:
        out.append(f"- 추격 (+{CHASE_PCT:g}% 이상): {_latency_perf(chase)}")
    if calm:
        out.append(f"- 그 외 (+{CHASE_PCT:g}% 미만): {_latency_perf(calm)}")
    dropped = [t for t in linked if (d := t.latency.score_drift) is not None and d <= -DRIFT_FLAT_PTS]
    held = [t for t in linked if (d := t.latency.score_drift) is not None and d > -DRIFT_FLAT_PTS]
    verdicts = [v for v in (_verdict("추격 매수", chase, calm), _verdict("점수 하락 진입", dropped, held)) if v]
    if verdicts:
        gap, cause, _ = max(verdicts, key=lambda v: v[0])
        small = min(len(g) for g in (chase, calm, dropped, held) if g) < MIN_CORR_SAMPLES
        out.append(
            "> 판정: " + " · ".join(v[2] for v in verdicts)
            + (f" → 손실 기여가 더 큰 쪽 = {cause} ({gap:+.2f}%p)" if gap > 0 else " → 두 요인 모두 뚜렷한 손실 기여 없음")
            + (" (표본 부족 · 참고용)" if small else "")
        )
    return out + [basis]
