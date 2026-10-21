"""analyze 전용 단발성 TR 조회 — 종목당 6개 TR을 순차 호출한다 (ka10059 는 금액·수량 2회).

  ka10059 투자자별 일별 순매수 금액(외국인·기관·개인·연기금 등) + 일별 종가·거래대금,
          외국인·기관 순매수 수량(주포 평단가용)  [KRX+NXT 통합]
  ka90013 종목 일별 프로그램매매  [KRX+NXT 통합]
  ka10014 공매도 추이 (최근 약 45일)
  ka10008 외국인 보유주식수·비중·한도소진률
  ka10013 신용(융자) 잔고·잔고율
  ka20068 대차거래 잔고 (최근 약 45일)

전역 4req/s 제한(http_gate)과 별도로 TR 호출 사이에 최소 TR_INTERVAL_SEC 간격을 강제한다
(여러 스레드·여러 종목 공통).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable

from api.ka10008 import fn_ka10008
from api.ka10013 import fn_ka10013
from api.ka10014 import fn_ka10014
from api.ka10059 import fetch_investor_daily, fn_ka10059
from api.ka20068 import fn_ka20068
from api.ka90013 import fn_ka90013
from utils.stock_lookup import sor_stk_cd

TR_INTERVAL_SEC = 0.5
_PERIOD_LOOKBACK_CAL_DAYS = 45
_QTY_RETRY_BACKOFF_SEC = (0.5, 1.5, 3.0)

TR_LABELS = {
    "ka10059": "투자자",
    "ka90013": "프로그램",
    "ka10014": "공매도",
    "ka10008": "외국인지분",
    "ka10013": "신용",
    "ka20068": "대차",
}

_throttle_lock = threading.Lock()
_last_tr_at = 0.0


@dataclass(frozen=True)
class InvestorDay:
    """순매수 금액(백만원, KRX+NXT 통합). foreign = 외국인 + 기타외국인, institution = 기관계."""

    dt: str
    close: int
    volume: int  # 주
    value: int  # 거래대금(백만원)
    individual: int
    foreign: int
    institution: int
    pension: int
    trust: int
    private_fund: int
    fin_invest: int
    provisional: bool = False  # 오늘 확정 전 잠정치(외국인·기관 등 추정치만, 개인 0)
    foreign_qty: int = 0  # 순매수 수량(주), 수량 조회 실패 시 0
    institution_qty: int = 0
    fin_invest_qty: int = 0  # 금융투자 순매수 수량(주) — 진성 기관 수량 보정용


@dataclass(frozen=True)
class ProgramDay:
    dt: str
    close: int
    volume: int
    buy_amt: int  # 백만원
    sell_amt: int  # 백만원
    net_amt: int  # 백만원
    net_qty: int  # 주


@dataclass(frozen=True)
class ShortDay:
    dt: str
    close: int
    volume: int
    short_qty: int  # 주
    weight: float  # 공매도 매매비중(%)
    avg_price: int  # 공매도 평균가(원)


@dataclass(frozen=True)
class ForeignDay:
    dt: str
    holding: int  # 보유주식수
    weight: float  # 보유비중(%)
    exhaustion: float  # 한도소진률(%)


@dataclass(frozen=True)
class CreditDay:
    dt: str
    balance: int  # 융자 잔고(주)
    balance_rate: float  # 잔고율(%)


@dataclass(frozen=True)
class LendingDay:
    dt: str
    balance: int  # 대차 잔고주수
    change: int  # 대차 증감(주)


@dataclass
class FlowData:
    """행 목록은 모두 최신→과거. 거래·집계가 없는 날(장 시작 전·휴장)은 제외된 상태.
    investor 의 오늘 잠정치 행은 포함되며 provisional=True 로 표시된다."""

    stk_cd: str
    stk_nm: str = ""
    prices: list[tuple[str, int]] = field(default_factory=list)  # (일자, 종가) 당일 장중 포함
    investor: list[InvestorDay] = field(default_factory=list)
    program: list[ProgramDay] = field(default_factory=list)
    short: list[ShortDay] = field(default_factory=list)
    foreign: list[ForeignDay] = field(default_factory=list)
    credit: list[CreditDay] = field(default_factory=list)
    lending: list[LendingDay] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.stk_nm}({self.stk_cd})" if self.stk_nm else self.stk_cd

    @property
    def has_any(self) -> bool:
        return bool(
            self.investor or self.program or self.short or self.foreign or self.credit or self.lending
        )

    @property
    def current_price(self) -> int:
        if self.program:
            return self.program[0].close
        return self.prices[0][1] if self.prices else 0

    @property
    def listed_shares(self) -> int:
        """외국인 보유주식수 ÷ 보유비중으로 추정한 상장주식수. 알 수 없으면 0."""
        for day in self.foreign:
            if day.weight > 0:
                return round(day.holding / (day.weight / 100))
        return 0


def _to_int(raw) -> int:
    """'+61300', '-7', '--19', '1,234' 등 부호 포함 문자열 → int. 해석 불가면 0."""
    text = str(raw or "").replace(",", "").strip()
    negative = text.startswith("-")
    digits = text.lstrip("+-")
    if not digits:
        return 0
    try:
        value = int(float(digits))
    except ValueError:
        return 0
    return -value if negative else value


def _to_float(raw) -> float:
    text = str(raw or "").replace(",", "").strip()
    negative = text.startswith("-")
    digits = text.lstrip("+-")
    if not digits:
        return 0.0
    try:
        value = float(digits)
    except ValueError:
        return 0.0
    return -value if negative else value


def _throttle() -> None:
    global _last_tr_at
    with _throttle_lock:
        wait = TR_INTERVAL_SEC - (time.monotonic() - _last_tr_at)
        if wait > 0:
            time.sleep(wait)
        _last_tr_at = time.monotonic()


def _rows(body: dict, tr: str, key: str) -> list[dict]:
    if body.get("return_code") not in (0, "0", None):
        raise RuntimeError(body.get("return_msg") or f"{tr} 조회 실패")
    return [row for row in body.get(key) or [] if isinstance(row, dict)]


def _period() -> tuple[str, str]:
    today = datetime.now()
    return (
        (today - timedelta(days=_PERIOD_LOOKBACK_CAL_DAYS)).strftime("%Y%m%d"),
        today.strftime("%Y%m%d"),
    )


def _load_investor_qty(host: str, stk_cd: str) -> dict[str, tuple[int, int, int]]:
    """일자 → (외국인+기타외국인, 기관계, 금융투자) 순매수 수량(주). 실패 시 빈 dict (금액 분석은 계속).
    같은 TR 을 금액 조회 직후 다시 부르면 429 가 잦아 백오프 후 재시도한다."""
    rows: list[dict] = []
    for attempt, backoff in enumerate(_QTY_RETRY_BACKOFF_SEC):
        time.sleep(backoff)
        _throttle()
        try:
            body, _ = fn_ka10059(host, sor_stk_cd(stk_cd), amt_qty_tp="2", trde_tp="0", unit_tp="1")
            rows = _rows(body, "ka10059", "stk_invsr_orgn")
            break
        except Exception as exc:
            if attempt == len(_QTY_RETRY_BACKOFF_SEC) - 1:
                print(f"[analyze] {stk_cd} ka10059(수량) 실패: {exc}", flush=True)
                return {}
    return _qty_by_date(rows)


def _qty_by_date(rows: list[dict]) -> dict[str, tuple[int, int, int]]:
    return {
        str(row.get("dt", "")): (
            _to_int(row.get("frgnr_invsr")) + _to_int(row.get("natfor")),
            _to_int(row.get("orgn")),
            _to_int(row.get("fnnc_invt")),
        )
        for row in rows
    }


def _investor_day(row: dict, qty: dict[str, tuple[int, int, int]], today: str) -> InvestorDay | None:
    """ka10059 금액 행 + 같은 날 수량 → InvestorDay. 거래량·종가가 0(장 시작 전·휴장)이면 None."""
    volume = _to_int(row.get("acc_trde_qty"))
    close = abs(_to_int(row.get("cur_prc")))
    if volume == 0 or close == 0:
        return None
    dt = str(row.get("dt", ""))
    individual = _to_int(row.get("ind_invsr"))
    foreign_qty, institution_qty, fin_invest_qty = qty.get(dt, (0, 0, 0))
    return InvestorDay(
        dt=dt,
        close=close,
        volume=volume,
        value=abs(_to_int(row.get("acc_trde_prica"))),
        individual=individual,
        foreign=_to_int(row.get("frgnr_invsr")) + _to_int(row.get("natfor")),
        institution=_to_int(row.get("orgn")),
        pension=_to_int(row.get("penfnd_etc")),
        trust=_to_int(row.get("invtrt")),
        private_fund=_to_int(row.get("samo_fund")),
        fin_invest=_to_int(row.get("fnnc_invt")),
        provisional=dt == today and individual == 0,
        foreign_qty=foreign_qty,
        institution_qty=institution_qty,
        fin_invest_qty=fin_invest_qty,
    )


def _load_investor(host: str, data: FlowData) -> None:
    body, _ = fn_ka10059(host, sor_stk_cd(data.stk_cd), amt_qty_tp="1", trde_tp="0", unit_tp="1")
    qty = _load_investor_qty(host, data.stk_cd)
    today = datetime.now().strftime("%Y%m%d")
    for row in _rows(body, "ka10059", "stk_invsr_orgn"):
        day = _investor_day(row, qty, today)
        if day is None:
            continue
        data.prices.append((day.dt, day.close))
        data.investor.append(day)


def fetch_investor_history(host: str, stk_cd: str, *, base_dt: str, min_rows: int) -> list[InvestorDay]:
    """base_dt(YYYYMMDD) 부터 과거로 min_rows 거래일 이상 투자자별 순매수 (최신→과거, 금액 + 수량).
    매매 복기용 — 과거 체결 시점의 주포 평단가·보유 기간 수급을 재구성한다.
    금액 조회 실패는 예외, 수량 조회 실패는 수량 0 으로 두고 계속한다 (주포 판정은 되지만 수량 추적 불가)."""
    code = sor_stk_cd(stk_cd)
    _throttle()
    amt_rows = fetch_investor_daily(host, code, min_rows, amt_qty_tp="1", dt=base_dt)
    qty: dict[str, tuple[int, int, int]] = {}
    for attempt, backoff in enumerate(_QTY_RETRY_BACKOFF_SEC):
        time.sleep(backoff)
        _throttle()
        try:
            qty = _qty_by_date(fetch_investor_daily(host, code, min_rows, amt_qty_tp="2", dt=base_dt))
            break
        except Exception as exc:
            if attempt == len(_QTY_RETRY_BACKOFF_SEC) - 1:
                print(f"[review] {stk_cd} ka10059(수량 · {base_dt}) 실패: {exc}", flush=True)
    today = datetime.now().strftime("%Y%m%d")
    days = [d for row in amt_rows if isinstance(row, dict) and (d := _investor_day(row, qty, today))]
    return sorted(days, key=lambda d: d.dt, reverse=True)


def _load_program(host: str, data: FlowData) -> None:
    body, _ = fn_ka90013(host, sor_stk_cd(data.stk_cd))
    for row in _rows(body, "ka90013", "stk_daly_prm_trde_trnsn"):
        volume = _to_int(row.get("trde_qty"))
        if volume == 0:
            continue
        data.program.append(
            ProgramDay(
                dt=str(row.get("dt", "")),
                close=abs(_to_int(row.get("cur_prc"))),
                volume=volume,
                buy_amt=_to_int(row.get("prm_buy_amt")),
                sell_amt=_to_int(row.get("prm_sell_amt")),
                net_amt=_to_int(row.get("prm_netprps_amt")),
                net_qty=_to_int(row.get("prm_netprps_qty")),
            )
        )


def _load_short(host: str, data: FlowData) -> None:
    strt_dt, end_dt = _period()
    body, _ = fn_ka10014(host, data.stk_cd, strt_dt=strt_dt, end_dt=end_dt)
    days = []
    for row in _rows(body, "ka10014", "shrts_trnsn"):
        volume = _to_int(row.get("trde_qty"))
        if volume == 0:
            continue
        days.append(
            ShortDay(
                dt=str(row.get("dt", "")),
                close=abs(_to_int(row.get("close_pric"))),
                volume=volume,
                short_qty=_to_int(row.get("shrts_qty")),
                weight=abs(_to_float(row.get("trde_wght"))),
                avg_price=abs(_to_int(row.get("shrts_avg_pric"))),
            )
        )
    data.short = sorted(days, key=lambda d: d.dt, reverse=True)


def _load_foreign(host: str, data: FlowData) -> None:
    body, _ = fn_ka10008(host, data.stk_cd)
    for row in _rows(body, "ka10008", "stk_frgnr"):
        holding = _to_int(row.get("poss_stkcnt"))
        if holding <= 0:
            continue
        data.foreign.append(
            ForeignDay(
                dt=str(row.get("dt", "")),
                holding=holding,
                weight=abs(_to_float(row.get("wght"))),
                exhaustion=abs(_to_float(row.get("limit_exh_rt"))),
            )
        )


def _load_credit(host: str, data: FlowData) -> None:
    body, _ = fn_ka10013(host, data.stk_cd)
    for row in _rows(body, "ka10013", "crd_trde_trend"):
        balance = _to_int(row.get("remn"))
        if balance <= 0:
            continue
        data.credit.append(
            CreditDay(
                dt=str(row.get("dt", "")),
                balance=balance,
                balance_rate=abs(_to_float(row.get("remn_rt"))),
            )
        )


def _load_lending(host: str, data: FlowData) -> None:
    strt_dt, end_dt = _period()
    body, _ = fn_ka20068(host, data.stk_cd, strt_dt=strt_dt, end_dt=end_dt)
    days = []
    for row in _rows(body, "ka20068", "dbrt_trde_trnsn"):
        balance = _to_int(row.get("rmnd"))
        if balance <= 0:
            continue
        days.append(
            LendingDay(
                dt=str(row.get("dt", "")),
                balance=balance,
                change=_to_int(row.get("dbrt_trde_irds")),
            )
        )
    data.lending = sorted(days, key=lambda d: d.dt, reverse=True)


_STEPS: tuple[tuple[str, Callable[[str, FlowData], None]], ...] = (
    ("ka10059", _load_investor),
    ("ka90013", _load_program),
    ("ka10014", _load_short),
    ("ka10008", _load_foreign),
    ("ka10013", _load_credit),
    ("ka20068", _load_lending),
)


def fetch_flow_data(host: str, stk_cd: str, stk_nm: str = "") -> FlowData:
    """TR 6건을 순차 호출. 개별 TR 실패는 errors에 기록하고 나머지는 계속 조회한다."""
    data = FlowData(stk_cd=stk_cd, stk_nm=stk_nm)
    for tr, load in _STEPS:
        _throttle()
        try:
            load(host, data)
        except Exception as exc:
            data.errors[tr] = str(exc) or exc.__class__.__name__
            print(f"[analyze] {stk_cd} {tr} 실패: {data.errors[tr]}", flush=True)
    return data
