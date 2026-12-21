"""
포트폴리오 비중 모니터링 — 종목별 현재 비중과 Max Weight 락.

  전체 자산 = 총매입금액 + D+2 추정예수금 (kt00004 계좌평가현황, 예수금이 없으면 D+0 예수금)
             D+0 예수금은 당일 매수분이 결제(D+2) 전까지 빠지지 않아 매입금액과 이중 계산되므로 D+2 를 쓴다.
  종목 비중 = 종목 매입금액 ÷ 전체 자산 (basis point 정수, 1bp = 0.01%)
  Max Weight = 종목당 MAX_WEIGHT_PCT(20%) — 추가 매수 여력 = ⌊전체 자산 × 20 / 100⌋ − 종목 매입금액

kt00004 는 계좌 단위 조회라 자주 부르면 조회 제한에 걸린다. PortfolioManager 가 결과를 REFRESH_MIN(10분) 캐시하고,
주문 접수 직후(trade_log.register_order → invalidate) 에만 다음 조회에서 새로 받는다.
분석 단계(recm·auto buy 채점)는 get_portfolio() 캐시를, 주문 직전·매도 진단은 refresh=True 로 최신 잔고를 쓴다.
금액·비중은 모두 정수 연산(// · math.floor)으로 계산해 부동소수점 오차를 피한다.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from utils.formatters import abs_int
from utils.stock_blacklist import normalize_stk_cd

_D2_CACHE_SEC = 15.0
_d2_cache: dict[str, tuple[float, int]] = {}

MAX_WEIGHT_PCT = 20  # 종목당 최대 비중 (%)
HEAVY_WEIGHT_PCT = 10  # auto sell 위험 가중 시작 비중 (%)
REFRESH_MIN = 10
_BP = 10_000  # 100% = 10,000bp


def _signed_float(raw) -> float | None:
    """'-000000012345' → -12345.0, 빈 값·형식 오류 → None."""
    text = str(raw or "").replace(",", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def bp_text(bp: int) -> str:
    """basis point → '12.34%' (표시 전용)."""
    sign = "-" if bp < 0 else ""
    bp = abs(bp)
    return f"{sign}{bp // 100}.{bp % 100:02d}%"


@dataclass(frozen=True)
class Position:
    code: str
    name: str
    qty: int
    avg_price: int
    price: int  # 현재가
    purchase: int  # 매입금액 (원)
    evaluation: int  # 평가금액 (원)

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})"

    @property
    def return_bp(self) -> int | None:
        """평단 대비 수익률 (bp, 내림)."""
        if self.avg_price <= 0 or self.price <= 0:
            return None
        return (self.price - self.avg_price) * _BP // self.avg_price


@dataclass
class Portfolio:
    deposit: int  # D+2 추정예수금
    total_purchase: int
    positions: dict[str, Position] = field(default_factory=dict)
    fetched_at: datetime = field(default_factory=datetime.now)
    day_pnl: float | None = None  # kt00004 tdy_lspft 당일투자손익 (원, 부호 포함)
    day_pnl_rate: float | None = None  # kt00004 tdy_lspft_rt 당일손익율 (%)

    @property
    def total_assets(self) -> int:
        return self.total_purchase + self.deposit

    @property
    def weight_cap(self) -> int:
        """종목당 최대 매입금액 (원)."""
        return self.total_assets * MAX_WEIGHT_PCT // 100

    def position(self, code: str) -> Position | None:
        return self.positions.get(normalize_stk_cd(code))

    def weight_bp(self, code: str) -> int:
        pos = self.position(code)
        if pos is None or self.total_assets <= 0:
            return 0
        return pos.purchase * _BP // self.total_assets

    def room(self, code: str) -> int:
        """Max Weight 까지 남은 추가 매수 가능 금액 (원, 0 이상)."""
        pos = self.position(code)
        return max(0, self.weight_cap - (pos.purchase if pos else 0))

    def locked(self, code: str, unit_price: int = 1) -> bool:
        """추가 매수 1주도 못 사면 락 (비중 한도 도달)."""
        return self.room(code) < max(1, unit_price)

    def heavy(self, code: str) -> bool:
        return self.weight_bp(code) >= HEAVY_WEIGHT_PCT * 100

    def weight_text(self, code: str) -> str:
        return f"비중 {bp_text(self.weight_bp(code))} (한도 {MAX_WEIGHT_PCT}%)"

    # -- 포트폴리오 리스크 (trading/portfolio_risk.py) 용: 평가금액 기준 ------------------

    @property
    def equity_value(self) -> int:
        """주식 평가금액 합계 (현재가 기준 노출액)."""
        return sum(p.evaluation for p in self.positions.values())

    @property
    def market_assets(self) -> int:
        """평가 기준 총자산 = 주식 평가금액 + D+2 예수금 (매수해도 예수금↔주식으로 옮겨갈 뿐 합계 불변)."""
        return self.equity_value + self.deposit

    def sector_groups(self, sector_of: Callable[[str], str] = None) -> dict[str, SectorExposure]:
        """보유 종목을 섹터(업종)별로 묶은 노출 현황 {섹터명: SectorExposure}. 업종 미확인은 '' 키."""
        sector_of = sector_of or stock_sector
        out: dict[str, SectorExposure] = {}
        for p in self.positions.values():
            name = sector_of(p.code)
            g = out.setdefault(name, SectorExposure(name))
            g.codes.append(p.code)
            g.names.append(p.name)
            g.value += p.evaluation
        return out


@dataclass
class SectorExposure:
    sector: str
    codes: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    value: int = 0  # 평가금액 합계

    @property
    def count(self) -> int:
        return len(self.codes)


def stock_sector(code: str) -> str:
    """종목 업종명. 데이터 소스: 키움 ka10099(종목정보 리스트) 응답의 upName — utils.stock_lookup 이
    전 종목 목록을 로컬 캐시에 저장해 두므로 추가 TR 호출이 없다. 업종이 없는 ETF·우선주 등은 ''.
    (업종 지수 등락·수급까지 필요하면 trading.sector_analyzer.get_stock_sector 가 ka10001·업종 TR 로 조회)"""
    from utils.stock_lookup import lookup_stock_meta

    return str(lookup_stock_meta(code).get("sector", "")).strip()


def stock_market_code(code: str) -> str:
    """'0' 코스피 / '10' 코스닥 / '' 미확인 (같은 ka10099 캐시)."""
    from utils.stock_lookup import lookup_stock_meta

    return str(lookup_stock_meta(code).get("market", "")).strip()


def remember_d2_deposit(host: str, deposit: int) -> None:
    """auto buy 가 조회한 kt00001 D+2 를 짧게 기억해 이후 잔고 조회의 비중 한도에 쓴다."""
    dep = max(0, int(deposit or 0))
    if dep <= 0 or not host:
        return
    _d2_cache[str(host)] = (time.monotonic(), dep)


def _cached_d2_deposit(host: str) -> int:
    """kt00001 D+2. 실패하면 0 — 잔고 조회 자체는 계속한다."""
    key = str(host or "")
    hit = _d2_cache.get(key)
    now = time.monotonic()
    if hit and now - hit[0] < _D2_CACHE_SEC and hit[1] > 0:
        return hit[1]
    try:
        from api.kt00001 import fetch_d2_deposit

        dep = max(0, int(fetch_d2_deposit(host) or 0))
    except Exception as exc:
        print(f"[portfolio] D+2 예수금 보정 조회 생략: {exc}", flush=True)
        return hit[1] if hit and hit[1] > 0 else 0
    if dep > 0:
        _d2_cache[key] = (now, dep)
    return dep


def _fetch(host: str) -> Portfolio:
    from api.kt00004 import fn_kt00004
    from utils.account import get_api_account_number
    from utils.kt00004_fields import holdings_rows, pick_field

    body = fn_kt00004(host, get_api_account_number())
    if body.get("return_code") not in (0, "0", None):
        raise RuntimeError(f"계좌 조회 실패: {body.get('return_msg', '알 수 없는 오류')}")
    positions: dict[str, Position] = {}
    for row in holdings_rows(body):
        code = normalize_stk_cd(str(row.get("stk_cd", "")))
        qty = abs_int(row.get("rmnd_qty"))
        if not code or qty <= 0:
            continue
        avg = abs_int(row.get("avg_prc"))
        price = abs_int(row.get("cur_prc"))
        positions[code] = Position(
            code,
            str(row.get("stk_nm") or "").strip(),
            qty,
            avg,
            price,
            abs_int(row.get("pur_amt")) or avg * qty,
            abs_int(row.get("evlt_amt")) or price * qty,
        )
    deposit = abs_int(pick_field(body, "d2_entra", "d2entra")) or abs_int(pick_field(body, "entr"))
    # 헤더 총매입이 비거나 종목 매입 합보다 작으면 종목 합을 쓴다. 과소 총매입은 비중 한도를 만원대로 줄인다.
    header_purchase = abs_int(pick_field(body, "tot_pur_amt", "tot_buy_amt"))
    position_purchase = sum(p.purchase for p in positions.values())
    total_purchase = max(header_purchase, position_purchase)
    # kt00004 d2_entra/entr 가 비거나 과소(샘플·잘림)여도 추정예탁으로 예수금을 보정한다.
    # (auto buy 예산은 kt00001 D+2 를 쓰는데 비중 한도만 매입액 기준으로 수십만원에 묶이던 문제 방지)
    deposit = _reconcile_deposit_with_assets(
        deposit,
        equity=sum(p.evaluation for p in positions.values()) or abs_int(pick_field(body, "tot_est_amt", "evlt_amt")),
        estimated_assets=abs_int(pick_field(body, "prsm_dpst_aset_amt", "aset_evlt_amt", "tot_evlt_amt")),
    )
    d2 = _cached_d2_deposit(host)
    if d2 > deposit:
        deposit = d2
    return Portfolio(
        deposit,
        total_purchase,
        positions,
        day_pnl=_signed_float(body.get("tdy_lspft")),
        day_pnl_rate=_signed_float(body.get("tdy_lspft_rt")),
    )


def _reconcile_deposit_with_assets(
    deposit: int,
    *,
    equity: int,
    estimated_assets: int,
    min_gap_krw: int = 1_000_000,
) -> int:
    """추정예탁 − 주식평가 ≈ 예수금. 응답 예수금이 이보다 현저히 작으면 보정."""
    dep = max(0, int(deposit or 0))
    eq = max(0, int(equity or 0))
    assets = max(0, int(estimated_assets or 0))
    if assets <= 0:
        return dep
    inferred = max(0, assets - eq)
    if inferred <= 0:
        return dep
    if inferred - dep >= min_gap_krw and dep < inferred * 0.5:
        return inferred
    return dep


def sync_portfolio_deposit(portfolio: Portfolio, deposit: int) -> bool:
    """auto buy 예산용 D+2(kt00001)로 포트폴리오 예수금을 맞춘다.

    비중 한도(weight_cap)·시황 주식비중 여력이 kt00004 과소 예수금에 묶이지 않게 한다.
    값이 바뀌면 True.
    """
    dep = max(0, int(deposit or 0))
    if dep <= 0:
        return False
    cur = max(0, int(getattr(portfolio, "deposit", 0) or 0))
    if cur == dep:
        return False
    # 예산 예수금이 잔고 응답보다 의미 있게 클 때만 상향(하향은 fit_budget 이 예산을 줄임)
    if dep > cur:
        portfolio.deposit = dep
        return True
    return False


class PortfolioManager:
    """kt00004 잔고 캐시: REFRESH_MIN 분 안에서는 마지막 결과 재사용, invalidate() 후 첫 조회만 새로 받는다."""

    def __init__(self, refresh_min: float = REFRESH_MIN) -> None:
        self.ttl = timedelta(minutes=refresh_min)
        self._lock = threading.Lock()
        self._cached: Portfolio | None = None
        self._stale = True

    def get(self, host: str, *, refresh: bool = False) -> Portfolio:
        with self._lock:
            cached = self._cached
            if refresh or self._stale or cached is None or datetime.now() - cached.fetched_at >= self.ttl:
                cached = self._cached = _fetch(host)
                self._stale = False
            return cached

    def invalidate(self) -> None:
        with self._lock:
            self._stale = True


_manager = PortfolioManager()


def get_portfolio(host: str, *, refresh: bool = False) -> Portfolio:
    return _manager.get(host, refresh=refresh)


def try_portfolio(host: str, *, refresh: bool = False) -> Portfolio | None:
    """조회 실패 시 None (추천·진단은 비중 정보 없이 계속)."""
    try:
        return get_portfolio(host, refresh=refresh)
    except Exception as exc:
        print(f"[portfolio] 잔고 조회 실패: {exc}", flush=True)
        return None


def invalidate_portfolio() -> None:
    """주문 접수 직후 호출 — 다음 get_portfolio 에서 잔고를 새로 받는다 (kt00004 단기 캐시도 비움)."""
    from api.kt00004 import invalidate_kt00004

    _manager.invalidate()
    invalidate_kt00004()
