"""
패닉 추매 검토 — Panic 시장에서 '매수 금지' 대신 종목별 추매(저가 매수) 적합도를 판정해 노출한다.

  시장 성격 : market_analyzer.PanicProfile (투매형 / 추세 붕괴형 / 혼합형, 반등 점수 0~100)
  종목 판정 : recm_scoring.evaluate_panic_buy → [ADD] panic_add / [WATCH] panic_watch / [BLOCK] panic_block
  실행 모드 : settings auto_buy.panic_mode
      block   — 기존처럼 Panic 시장 매수 차단 (검토 없음)
      review  — (기본) 판정만 노출, 어떤 경로로도 주문하지 않음
      approve — ✅ 추매 승인 종목만 텔레그램 승인 대기 → y 입력 시 매수 (auto sell 승인과 같은 5분 타임아웃)
  배정액    : 일반 배정액(잔액) × 30% (반등 점수 ≥ 70 이면 50%) · Max Weight 20% 여력 안에서만
  손절가    : 신규 max(당일 저가 -1%, 매수가 × 93%) / 추매 max(당일 저가 -1%, 새 평단 × 93%) → auto_stop 등록

기록 : logs/panic/panic_review.csv (일시·시장·패닉 성격·반등 점수·종목·판정·근거·현재가) — 같은 날 같은 판정은 1회
성과 : panic_performance — 기록 종목의 1·5·20거래일 수익률을 판정별로 집계
백테스트: run_panic_backtest — 과거 지수 -3% 이하 급락일마다 판정 → 5·20거래일 수익률을 판정별로 집계
"""

from __future__ import annotations

import csv
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import pandas as pd

from api.ka20006 import INDS_KOSDAQ, INDS_KOSPI
from trading import market_analyzer
from trading.market_analyzer import (
    MarketStatus,
    build_panic_profile,
    index_frame,
    past_market_flow,
    stock_market,
)
from trading.portfolio_manager import Portfolio
from trading.recm_scoring import PanicBuy, evaluate_panic_buy
from trading.sector_analyzer import COMPANY_GAP_PCT, SectorStatus, get_stock_sector
from trading.stock_recommender import API_SLEEP_SEC, load_daily_frame, load_supply_frame
from trading.supply_analyzer import SUPPLY_ROWS, compute_windows
from utils.settings import get_panic_mode

LOG_DIR = Path(__file__).resolve().parent.parent / "logs" / "panic"
LOG_PATH = LOG_DIR / "panic_review.csv"
FIELDS = ["일시", "시장", "패닉 성격", "반등 점수", "종목", "판정", "근거", "현재가"]
PERF_HORIZONS = (1, 5, 20)
BT_HORIZONS = (5, 20)
MAX_HOLDINGS = 20
DAILY_ROWS = 130
STRATEGY_TAG = "panic_buy"
MODE_LABELS = {"block": "차단", "review": "검토만 · 주문 없음", "approve": "승인 후 주문"}
VERDICTS = {"panic_add": "[ADD] 추매 승인", "panic_watch": "[WATCH] 관망", "panic_block": "[BLOCK] 추매 금지"}
_MARKET_INDEX = {"0": ("KOSPI", "코스피", INDS_KOSPI, "0"), "10": ("KOSDAQ", "코스닥", INDS_KOSDAQ, "1")}


@dataclass
class PanicItem:
    code: str
    name: str
    market: MarketStatus
    buy: PanicBuy
    score: int | None = None  # Panic 상한(50점) 적용 전 총점 (추천 종목만)

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})"


# ---------------------------------------------------------------------------
# 판정
# ---------------------------------------------------------------------------


def review_stock(
    host: str,
    code: str,
    name: str,
    market: MarketStatus,
    portfolio: Portfolio | None,
    *,
    daily: pd.DataFrame | None = None,
    sector: SectorStatus | None = None,
    supply: pd.DataFrame | None = None,
    log: bool = True,
) -> PanicBuy:
    """한 종목 패닉 추매 판정 (일봉·수급·업종 재사용 가능). 데이터 실패는 panic_block."""
    try:
        if daily is None or daily.empty:
            daily = load_daily_frame(host, code, DAILY_ROWS)
            time.sleep(API_SLEEP_SEC)
        if supply is None or len(supply) < SUPPLY_ROWS - 1:
            supply = load_supply_frame(host, code, SUPPLY_ROWS)
        if sector is None:
            sector = get_stock_sector(host, code)
        buy = evaluate_panic_buy(code, portfolio, daily, sector, compute_windows(supply), market, supply=supply)
    except Exception as exc:
        buy = PanicBuy("panic_block", f"데이터 조회 실패 → 판정 불가 ({exc})")
    if log:
        log_review(PanicItem(code, name, market, buy))
    return buy


def review_holdings(
    host: str,
    portfolio: Portfolio,
    markets: dict[str, MarketStatus],
    progress: Callable[[str], None] | None = None,
) -> list[PanicItem]:
    """Panic 시장 소속 보유 종목만 판정 (최대 MAX_HOLDINGS)."""
    targets: list[tuple[object, MarketStatus]] = []
    for pos in portfolio.positions.values():
        st = markets.get(stock_market(host, pos.code))
        if st is not None and st.panic:
            targets.append((pos, st))
    items: list[PanicItem] = []
    for idx, (pos, st) in enumerate(targets[:MAX_HOLDINGS], 1):
        if progress and idx == 1:
            progress(f"[panic] Panic 시장 보유 종목 {min(len(targets), MAX_HOLDINGS)}개 패닉 추매 검토 중")
        items.append(PanicItem(pos.code, pos.name, st, review_stock(host, pos.code, pos.name, st, portfolio)))
        time.sleep(API_SLEEP_SEC)
    return items


def sort_items(items: list[PanicItem]) -> list[PanicItem]:
    order = {"panic_add": 0, "panic_watch": 1, "panic_block": 2}
    return sorted(items, key=lambda i: (order.get(i.buy.kind, 3), -i.buy.hits, -(i.score or 0)))


# ---------------------------------------------------------------------------
# 기록
# ---------------------------------------------------------------------------

_logged: set[tuple[str, str, str]] = set()
_log_lock = threading.Lock()


def log_review(item: PanicItem) -> bool:
    """판정 1건 기록. 같은 날 같은 종목·판정은 프로세스 안에서 1회만."""
    now = datetime.now()
    key = (now.strftime("%Y%m%d"), item.code, item.buy.kind)
    profile = item.market.panic_profile
    row = {
        "일시": now.strftime("%Y-%m-%d %H:%M:%S"),
        "시장": item.market.kr_name,
        "패닉 성격": profile.title if profile else "판정 불가",
        "반등 점수": profile.rebound_score if profile else "",
        "종목": item.label,
        "판정": item.buy.label,
        "근거": item.buy.reason + (" | " + " / ".join(item.buy.evidence) if item.buy.evidence else ""),
        "현재가": item.buy.price or "",
    }
    with _log_lock:
        if key in _logged:
            return False
        _logged.add(key)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        new = not LOG_PATH.exists()
        try:
            with LOG_PATH.open("a", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=FIELDS)
                if new:
                    writer.writeheader()
                writer.writerow(row)
        except OSError as exc:
            print(f"[panic] 기록 실패: {exc}", flush=True)
            return False
    return True


# ---------------------------------------------------------------------------
# 리포트 (일반 텍스트 줄 — HTML 리포트는 호출 측에서 esc)
# ---------------------------------------------------------------------------


def market_header_lines(markets: list[MarketStatus]) -> list[str]:
    """'🔴 [시황] 코스닥 Panic (-3.4%) — 🧯 투매형 패닉 (반등 점수 72/100)' + 근거 줄."""
    lines: list[str] = []
    for st in markets:
        p = st.panic_profile
        lines.append(f"[시황] {st.kr_name} Panic ({st.change_pct:+.1f}%) — {p.headline if p else '패닉 성격 판정 불가'}")
        lines.append(f"  근거: {p.evidence_text if p else '지수 데이터 부족'}")
    return lines


def buy_detail_lines(buy: PanicBuy, indent: str = "   ") -> list[str]:
    """승인 종목의 상대 강도·지지·손절가 줄."""
    if not buy.can_buy:
        return []
    lines = [f"{indent}- {e[2:].strip()}" for e in buy.evidence[1:3]]
    lines.append(f"{indent}- 패닉 손절가 {buy.stop:,}원 ({buy.stop_label})")
    return lines


def item_lines(rank: int, item: PanicItem) -> list[str]:
    head = f"{item.buy.icon} {rank}. {item.label} — {item.buy.headline}"
    if item.score is not None:
        head += f" · 상한 전 {item.score}점"
    return [head, *buy_detail_lines(item.buy)]


def stock_lines(buy: PanicBuy) -> list[str]:
    """recm·anal 종목 블록용 짧은 판정 (머리 줄 + 승인 상세)."""
    return [f"* 패닉 추매 검토: {buy.icon} {buy.headline}", *buy_detail_lines(buy, "   ")]


def review_lines(
    items: list[PanicItem],
    mode: str | None = None,
    markets: list[MarketStatus] | None = None,
    *,
    title: str = "",
) -> list[str]:
    """'패닉 추매 검토 (모드: 검토만 · 주문 없음)' 블록."""
    mode = mode or get_panic_mode()
    if markets is None:
        seen: dict[str, MarketStatus] = {}
        for i in items:
            seen.setdefault(i.market.market, i.market)
        markets = list(seen.values())
    lines = market_header_lines(markets)
    lines.append(f"[패닉 추매 검토]{f' — {title}' if title else ''} (모드: {MODE_LABELS.get(mode, mode)})")
    if not items:
        lines.append("  검토 대상 종목 없음")
        return lines
    for rank, item in enumerate(sort_items(items), 1):
        lines += item_lines(rank, item)
    adds = sum(1 for i in items if i.buy.can_buy)
    if mode == "review" and adds:
        lines.append(f"* 검토 모드라 주문하지 않습니다 (승인 {adds}종목). 주문하려면 panic mode approve")
    return lines


def review_html(items: list[PanicItem], mode: str | None = None, *, title: str = "") -> str:
    """텔레그램 HTML 블록 (검토 제목 줄만 굵게)."""
    from utils.tg_format import bold, esc

    return "\n".join(
        bold(esc(line)) if line.startswith("[패닉 추매 검토]") else esc(line)
        for line in review_lines(items, mode, title=title)
    )


# ---------------------------------------------------------------------------
# approve 모드 — 승인 대기 큐 (auto sell 승인과 같은 구조)
# ---------------------------------------------------------------------------


@dataclass
class PanicOrder:
    code: str
    name: str
    market: str  # "0" / "10"
    budget_pct: int
    stop: int
    low_stop: int
    stop_label: str
    held: bool
    price: int  # 판정 시점 현재가
    gemini_note: str = ""
    y_excluded: bool = False  # strict REJECT — y 전체 승인에서 제외, 번호만
    orig_budget_pct: int = 0  # CAUTION 전 배정%

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})"


@dataclass
class PanicPending:
    orders: list[PanicOrder]
    budget: int  # 승인 시 사용할 잔액 (auto buy 예산 − 일반 매수 집행액)
    limit_ticks: int
    source: str = "auto buy"
    gemini_excluded: list[PanicOrder] = field(default_factory=list)


_pending_lock = threading.Lock()
_pending: PanicPending | None = None
_pending_expires = 0.0
_pending_token = 0
_pending_timer: threading.Timer | None = None
_last_expired_at = 0.0


def orders_from(items: list[PanicItem]) -> list[PanicOrder]:
    return [
        PanicOrder(i.code, i.name, i.market.market, i.buy.budget_pct, i.buy.stop, i.buy.low_stop,
                   i.buy.stop_label, i.buy.held, i.buy.price)
        for i in sort_items(items)
        if i.buy.can_buy
    ]


def _cancel_timer() -> None:
    global _pending_timer
    if _pending_timer is not None:
        _pending_timer.cancel()
        _pending_timer = None


def set_pending(pending: PanicPending, timeout_sec: int, on_expire: Callable[[PanicPending], None] | None = None) -> bool:
    """approve 모드에서만 대기 큐 등록. 다른 모드면 False (주문 경로 차단)."""
    global _pending, _pending_expires, _pending_token, _pending_timer
    if get_panic_mode() != "approve" or not pending.orders:
        return False
    with _pending_lock:
        _cancel_timer()
        _pending = pending
        _pending_expires = time.time() + timeout_sec
        _pending_token += 1
        timer = threading.Timer(timeout_sec, _expire, args=(_pending_token, on_expire))
        timer.daemon = True
        _pending_timer = timer
        timer.start()
    return True


def _expire(token: int, on_expire: Callable[[PanicPending], None] | None) -> None:
    global _pending, _last_expired_at
    with _pending_lock:
        if token != _pending_token or _pending is None:
            return
        pending, _pending = _pending, None
        _last_expired_at = time.time()
    if on_expire:
        on_expire(pending)


def has_pending() -> bool:
    with _pending_lock:
        return _pending is not None and time.time() < _pending_expires


def recently_expired(within_sec: float = 600) -> bool:
    with _pending_lock:
        return _pending is None and _last_expired_at > 0 and time.time() - _last_expired_at < within_sec


def take_pending() -> PanicPending | None:
    global _pending
    with _pending_lock:
        if _pending is None or time.time() >= _pending_expires:
            return None
        pending, _pending = _pending, None
        _cancel_timer()
        return pending


def clear_pending() -> PanicPending | None:
    global _pending
    with _pending_lock:
        pending, _pending = _pending, None
        _cancel_timer()
        return pending


def pending_snapshot() -> PanicPending | None:
    """승인 대기 사본 (번호 선택 검증용). 없거나 만료됐으면 None."""
    with _pending_lock:
        if _pending is None or time.time() >= _pending_expires:
            return None
        return replace(_pending, orders=list(_pending.orders))


def review_items(pending: PanicPending) -> list:
    """패닉 추매 승인 대기 → AI 전문가 그룹 검토 입력."""
    from trading.expert_review import SIDE_BUY, ReviewItem

    items = []
    for o in pending.orders:
        kind = "추매" if o.held else "저가 매수"
        evidence = [
            f"소속 시장 Panic · 패닉 추매 판정 승인 (상대 강도·지지선·개별 악재 아님 조건 충족)",
            f"판정가 {o.price:,}원 · 손절가 {o.stop:,}원 ({(o.stop / o.price - 1) * 100:+.1f}%, {o.stop_label})",
            f"권장 배정 {o.budget_pct}% (일반 배정액 대비) · {'기존 보유 종목 추매' if o.held else '신규 진입'}",
        ]
        items.append(ReviewItem(o.code, o.label, SIDE_BUY, f"{kind} 배정 {o.budget_pct}% (잔액 {pending.budget:,}원 기준)", evidence))
    return items


def pending_prompt(pending: PanicPending, timeout_sec: int, *, review=None, hint: str = "") -> str:
    lines = [f"[패닉 추매 승인 대기] ({pending.source} · 잔액 {pending.budget:,}원)"]
    for idx, o in enumerate(pending.orders, 1):
        kind = "추매" if o.held else "저가 매수"
        y_tag = " · y제외(번호만)" if o.y_excluded else ""
        note = f" · {o.gemini_note}" if o.gemini_note else ""
        lines.append(
            f"{idx}. {o.label} {kind} — 배정 {o.budget_pct}% · 판정가 {o.price:,}원 · "
            f"손절가 {o.stop:,}원 ({o.stop_label}){note}{y_tag}"
        )
        if review is not None:
            lines += review.lines_for(o.code)
    if pending.gemini_excluded:
        lines.append("* AI제외 (soft REJECT):")
        for o in pending.gemini_excluded:
            lines.append(f"  - {o.label}: {o.gemini_note or 'REJECT'}")
    if review is not None:
        lines.append(review.footer())
    lines.append(hint or "* 매수: [ y ] / 취소: [ n ]")
    lines.append(f"* {timeout_sec // 60}분 안에 응답 없으면 자동 취소")
    return "\n".join(lines)


@dataclass
class PanicExecution:
    order: PanicOrder
    qty: int = 0
    unit: int = 0
    ord_no: str = ""
    stop: int = 0
    new_avg: int = 0
    skip: str = ""
    error: str = ""

    @property
    def ordered(self) -> bool:
        return bool(self.ord_no) and not self.error


def execute_pending(host: str, pending: PanicPending) -> list[PanicExecution]:
    """
    y 승인된 패닉 추매 실행. approve 모드·장 시간·Panic 지속·매수 차단 사유·Max Weight 를 다시 확인한다.
    배정액 = min(잔액 × 배정%, Max Weight 여력) → 1주도 못 사면 건너뜀. 주문 간 0.3초.
    """
    from trading import auto_stop
    from trading.auto_buy import (
        ORDER_INTERVAL_SEC,
        AutoBuyError,
        BuyCandidate,
        _quote,
        _send_buy,
        fit_budget_to_deposit,
        market_closed_reason,
    )
    from trading.fractional_manager import manager as fractional, position_notional_krw, split_buy_done_today
    from trading.market_analyzer import get_market_status
    from trading.portfolio_manager import MAX_WEIGHT_PCT, get_portfolio, sync_portfolio_deposit
    from trading.recm_scoring import ScaleIn
    from utils.krx_tick import price_plus_ticks
    from utils.sell_cooldown import buy_block_reason
    from utils.settings import get_max_holdings
    from utils.stock_blacklist import trade_block_reason

    if get_panic_mode() != "approve":
        raise AutoBuyError("panic_mode 가 approve 가 아니라 주문하지 않습니다.")
    closed = market_closed_reason()
    if closed:
        raise AutoBuyError(closed)
    portfolio = get_portfolio(host, refresh=True)
    fitted, _deposit = fit_budget_to_deposit(host, pending.budget)
    try:
        from trading.portfolio_manager import remember_d2_deposit

        remember_d2_deposit(host, _deposit)
    except Exception as exc:
        print(f"[panic] D+2 기억 생략: {exc}", flush=True)
    sync_portfolio_deposit(portfolio, _deposit)
    markets = get_market_status(host)
    states = fractional.snapshot()
    watched = auto_stop.registered_codes()
    max_hold = get_max_holdings()
    free = None if max_hold <= 0 else max(0, max_hold - len(set(portfolio.positions) | watched))

    rem = fitted
    out: list[PanicExecution] = []
    sent = 0
    for o in pending.orders:
        ex = PanicExecution(o)
        out.append(ex)
        held = portfolio.position(o.code)
        holding = held is not None and int(getattr(held, "qty", 0) or 0) > 0
        st = states.get(o.code)
        m = markets.get(o.market)
        pending_buy = bool(st and st.has_pending("buy"))
        closed_out = (not holding) and (not pending_buy)
        ex.skip = (
            ("Panic 해제 — 일반 auto buy 기준을 따르세요" if m is not None and not m.panic else "")
            or (
                "분할 매수 한도 완료"
                if holding and st and st.is_buy_blocked(position_notional_krw(held))
                else ""
            )
            or ("분할 주문 체결 대기 중" if st and st.pending else "")
            or (
                "당일 분할 매수 완료 — 다음 회차는 다음 거래일"
                if holding and split_buy_done_today(o.code, st, held=True, score=getattr(o, "score", None))
                else ""
            )
            or trade_block_reason(o.code)
            or buy_block_reason(o.code)
            or ("이미 매수 주문 접수됨 (체결 대기 중)" if held is None and o.code in watched else "")
            or (f"보유 종목 상한({max_hold}종) 도달" if held is None and free is not None
                and sum(1 for e in out if e.ordered and not e.order.held) >= free else "")
        )
        if ex.skip:
            continue
        price, upper = _quote(host, o.code)
        if price <= 0:
            ex.skip = "현재가 조회 실패"
            continue
        c = BuyCandidate(0, o.code, o.name, 0, 0, 0.0, o.low_stop if held else o.stop)
        c.price = price
        c.order_price = min(price_plus_ticks(price, pending.limit_ticks), upper or 10**12) if pending.limit_ticks > 0 else 0
        if price <= c.stop:
            ex.skip = f"현재가 {price:,}원 ≤ 패닉 손절가 {c.stop:,}원"
            continue
        if held is not None:
            c.scale_in = ScaleIn("add", qty=held.qty, avg_price=held.avg_price)
            c.held_qty, c.held_avg = held.qty, held.avg_price
        if closed_out:
            c.step, c.target_budget = 0, 0
        elif st:
            c.step, c.target_budget = st.buy_step, st.target_budget
        room = portfolio.room(o.code)
        if c.step == 0 or c.target_budget <= 0:
            c.target_budget = min(rem, room)
        alloc = min(rem * o.budget_pct // 100, room)
        c.qty = alloc // c.unit
        if c.qty < 1:
            ex.skip = (
                f"계좌 최대 비중 {MAX_WEIGHT_PCT}% 여력 부족 ({room:,}원)" if room < c.unit
                else f"배정 {alloc:,}원 < 1주 {c.unit:,}원"
            )
            continue
        try:
            from utils.settings import get_auto_buy_settings

            min_order = max(0, int(get_auto_buy_settings().get("min_order_amount_krw", 100000)))
        except (TypeError, ValueError):
            min_order = 100000
        notional = int(c.qty) * int(c.unit or 0)
        if min_order > 0 and (alloc < min_order or notional < min_order):
            ex.skip = f"최소주문금액 미달 (배정 {alloc:,}원 · 주문 {notional:,}원 < {min_order:,}원)"
            c.qty = 0
            continue
        if sent:
            time.sleep(ORDER_INTERVAL_SEC)
        _send_buy(host, c, STRATEGY_TAG)
        sent += 1
        ex.qty, ex.unit, ex.ord_no, ex.error = c.qty, c.unit, c.ord_no, c.error
        ex.stop = c.new_stop or c.stop
        ex.new_avg = c.new_avg
        if ex.ordered:
            rem -= c.amount
    return out


def execution_lines(results: list[PanicExecution]) -> list[str]:
    ordered = [r for r in results if r.ordered]
    lines = ["====================", "[1] 패닉 추매 실행 (Panic Buy)", "====================", f"* 주문 접수: {len(ordered)}/{len(results)}종목"]
    for idx, r in enumerate(results, 1):
        o = r.order
        if r.ordered:
            avg = f" · 예상 평단 {r.new_avg:,}원" if r.new_avg else ""
            lines.append(
                f"[OK] {idx}. {o.label} {r.qty:,}주 x {r.unit:,}원 = {r.qty * r.unit:,}원 (주문번호 {r.ord_no}){avg}"
            )
            lines.append(f" - 손절가 {r.stop:,}원 auto_stop 감시 등록")
        elif r.error:
            lines.append(f"[ERR] {idx}. {o.label} {r.error}")
        else:
            lines.append(f"[SKIP] {idx}. {o.label} 미주문 ({r.skip})")
    return lines


# ---------------------------------------------------------------------------
# 성과 (기록된 판정의 1·5·20거래일 수익률)
# ---------------------------------------------------------------------------


def _read_log() -> pd.DataFrame:
    if not LOG_PATH.exists():
        return pd.DataFrame(columns=FIELDS)
    return pd.read_csv(LOG_PATH, encoding="utf-8-sig", dtype=str).fillna("")


def _code_of(label: str) -> str:
    return label.rsplit("(", 1)[-1].rstrip(")") if "(" in label else label


def _forward_returns(closes: pd.DataFrame, base_date: str, base_price: float, horizons: tuple[int, ...]) -> dict[int, float | None]:
    dates = closes["date"].tolist()
    idx = max((j for j, d in enumerate(dates) if d <= base_date), default=None)
    out: dict[int, float | None] = {}
    for h in horizons:
        j = None if idx is None else idx + h
        out[h] = (
            round((float(closes["close"].iloc[j]) / base_price - 1) * 100, 2)
            if j is not None and j < len(dates) and base_price > 0
            else None
        )
    return out


def _verdict_key(label: str) -> str:
    if "승인" in label:
        return "panic_add"
    if "관망" in label:
        return "panic_watch"
    return "panic_block"


def _summary_table(df: pd.DataFrame, group: str, horizons: tuple[int, ...], names: dict[str, str]) -> list[str]:
    lines: list[str] = []
    for key, sub in df.groupby(group):
        cells = []
        for h in horizons:
            col = sub[f"ret{h}"].dropna().astype(float)
            if col.empty:
                cells.append(f"{h}일 -")
            else:
                cells.append(f"{h}일 평균 {col.mean():+.2f}% · 승률 {(col > 0).mean() * 100:.0f}% (n={len(col)})")
        lines.append(f"{names.get(str(key), str(key))} {len(sub)}건 | " + " / ".join(cells))
    return lines


def panic_performance(host: str, progress: Callable[[str], None] | None = None) -> str:
    df = _read_log()
    if df.empty:
        return f"[패닉 추매] 기록이 없습니다 ({LOG_PATH.name}). Panic 장에서 auto buy·recm·anal 실행 시 쌓입니다."
    df["code"] = df["종목"].map(_code_of)
    df["date"] = df["일시"].str.slice(0, 10).str.replace("-", "")
    df["price"] = pd.to_numeric(df["현재가"], errors="coerce")
    df["verdict"] = df["판정"].map(_verdict_key)
    oldest = datetime.strptime(df["date"].min(), "%Y%m%d")
    rows = (datetime.now() - oldest).days + max(PERF_HORIZONS) + 10
    for h in PERF_HORIZONS:
        df[f"ret{h}"] = None
    codes = sorted(df["code"].unique())
    for idx, code in enumerate(codes, 1):
        if progress:
            progress(f"[panic perf] 일봉 조회 {idx}/{len(codes)} ({code})")
        try:
            closes = load_daily_frame(host, code, rows)[["date", "close"]]
        except Exception as exc:
            print(f"[panic perf] {code} 일봉 조회 실패: {exc}", flush=True)
            continue
        for i in df.index[df["code"] == code]:
            rets = _forward_returns(closes, df.at[i, "date"], float(df.at[i, "price"] or 0), PERF_HORIZONS)
            for h, v in rets.items():
                df.at[i, f"ret{h}"] = v
        time.sleep(API_SLEEP_SEC)
    lines = [
        f"[패닉 추매 판정 성과] — 기록 {len(df)}건 · {df['date'].min()} ~ {df['date'].max()}",
        "판정 시점 현재가 대비 1·5·20거래일 뒤 종가 수익률 (기간 미도래 건은 제외)",
        "",
        *_summary_table(df, "verdict", PERF_HORIZONS, VERDICTS),
        "",
        "패닉 성격별:",
        *_summary_table(df, "패닉 성격", PERF_HORIZONS, {}),
        "",
        f"* 파일: {LOG_PATH.name}",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 백테스트 (과거 지수 -3% 이하 급락일)
# ---------------------------------------------------------------------------


def crash_dates(frame: pd.DataFrame, min_history: int = 61) -> list[int]:
    """지수 일봉에서 당일 등락률 ≤ -3% 인 행 인덱스 (MA60·거래대금 평균이 채워진 뒤부터)."""
    if frame is None or len(frame) <= min_history:
        return []
    change = frame["close"].astype(float).pct_change() * 100
    mask = (change <= market_analyzer.PANIC_DROP_PCT) & (frame.index >= min_history - 1)
    return frame.index[mask].tolist()


def _bt_market(host: str, market: str, rows: int) -> tuple[MarketStatus, pd.DataFrame, dict[str, MarketStatus]]:
    """시장별 지수 일봉과 급락일마다 PanicProfile 을 붙인 MarketStatus."""
    name, kr_name, inds_cd, mrkt_tp = _MARKET_INDEX[market]
    frame = index_frame(host, inds_cd, rows)
    by_date: dict[str, MarketStatus] = {}
    for i in crash_dates(frame):
        dates = frame["date"].iloc[max(0, i - market_analyzer.FLOW_LOOKBACK_DAYS + 1): i + 1].tolist()
        try:
            flows = [past_market_flow(host, mrkt_tp, inds_cd, d) for d in dates]
        except Exception as exc:
            print(f"[panic bt] {name} {frame['date'].iloc[i]} 수급 조회 실패: {exc}", flush=True)
            flows = None
        hist = frame.iloc[: i + 1]
        close = float(hist["close"].iloc[-1])
        st = MarketStatus(market, name, kr_name, close=close, change_pct=(close / float(hist["close"].iloc[-2]) - 1) * 100)
        st.panic_profile = build_panic_profile(hist, flows)
        by_date[str(frame["date"].iloc[i])] = st
    return MarketStatus(market, name, kr_name), frame, by_date


def run_panic_backtest(
    host: str,
    stocks: list[tuple[str, str]],
    *,
    days: int = 250,
    on_status: Callable[[str], None] | None = None,
) -> str:
    """stocks: [(code, name)]. 최근 days 거래일의 지수 급락일마다 패닉 추매 판정 → 이후 5·20거래일 수익률."""
    if not stocks:
        return "백테스트할 종목이 없습니다."
    index_rows = days + 70
    markets: dict[str, dict[str, MarketStatus]] = {}
    for market in _MARKET_INDEX:
        try:
            _, frame, by_date = _bt_market(host, market, index_rows)
        except Exception as exc:
            print(f"[panic bt] 지수 조회 실패 ({market}): {exc}", flush=True)
            by_date = {}
        markets[market] = by_date
    total_days = sum(len(v) for v in markets.values())
    if on_status:
        counts = " · ".join(f"{_MARKET_INDEX[m][1]} {len(v)}일" for m, v in markets.items())
        on_status(f"[panic bt] 지수 {market_analyzer.PANIC_DROP_PCT:g}% 이하 급락일: {counts} — 종목 {len(stocks)}개 판정 시작")
    if total_days == 0:
        return f"최근 {days}거래일 안에 지수 {market_analyzer.PANIC_DROP_PCT:g}% 이하 급락일이 없어 백테스트할 수 없습니다."

    rows: list[dict] = []
    failed: list[str] = []
    for idx, (code, name) in enumerate(stocks, 1):
        try:
            by_date = markets.get(stock_market(host, code), {})
            if not by_date:
                continue
            daily = load_daily_frame(host, code, days + DAILY_ROWS)
            time.sleep(API_SLEEP_SEC)
            supply = load_supply_frame(host, code, days + SUPPLY_ROWS)
            dates = daily["date"].tolist()
            close = daily["close"].astype(float)
            for d, st in by_date.items():
                if d not in dates:
                    continue
                i = dates.index(d)
                hist = daily.iloc[: i + 1]
                sup = supply[supply["date"] <= d].tail(SUPPLY_ROWS)
                prev = float(close.iloc[i - 1]) if i > 0 else 0.0
                chg = (float(close.iloc[i]) / prev - 1) * 100 if prev else 0.0
                relation = "company" if chg - st.change_pct <= -COMPANY_GAP_PCT else ""
                buy = evaluate_panic_buy(code, None, hist, None, compute_windows(sup), st, supply=sup, relation=relation)
                row = {
                    "date": d, "code": code, "name": name, "market": st.kr_name,
                    "index_change": round(st.change_pct, 2), "stock_change": round(chg, 2),
                    "profile": st.panic_profile.title if st.panic_profile else "",
                    "rebound": st.panic_profile.rebound_score if st.panic_profile else "",
                    "verdict": buy.kind, "hits": buy.hits, "reason": buy.reason, "close": float(close.iloc[i]),
                }
                for h in BT_HORIZONS:
                    row[f"ret{h}"] = (
                        round((float(close.iloc[i + h]) / float(close.iloc[i]) - 1) * 100, 2) if i + h < len(daily) else None
                    )
                rows.append(row)
            print(f"[panic bt] ({idx}/{len(stocks)}) {name}({code}) 완료", flush=True)
        except Exception as exc:
            failed.append(f"{name}({code})")
            print(f"[panic bt] ({idx}/{len(stocks)}) {name}({code}) 실패: {exc}", flush=True)
        if on_status and idx % 5 == 0 and idx < len(stocks):
            on_status(f"[panic bt] {idx}/{len(stocks)} 종목 처리")
        time.sleep(API_SLEEP_SEC)

    if not rows:
        return "급락일에 판정할 수 있는 종목 데이터가 없습니다."
    df = pd.DataFrame(rows)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    out_path = LOG_DIR / f"panic_bt_{datetime.now():%Y%m%d%H%M%S}.csv"
    df.to_csv(out_path, index=False, encoding="utf-8-sig")
    crash_list = " · ".join(
        f"{st.kr_name} {d[4:6]}/{d[6:]} {st.change_pct:+.1f}% {st.panic_profile.title.split(' ', 1)[0] if st.panic_profile else ''}"
        for by_date in markets.values() for d, st in sorted(by_date.items())
    )
    lines = [
        f"[패닉 추매 백테스트] — 최근 {days}거래일 · 지수 {market_analyzer.PANIC_DROP_PCT:g}% 이하 급락 {total_days}일 · "
        f"{df['code'].nunique()}종목 · {len(df)}건" + (f" · 실패 {len(failed)}종목" if failed else ""),
        f"급락일: {crash_list}",
        "※ 업종 대신 지수 대비 종목 등락(-4%p 이하 = 개별 악재)으로 판정 · 보유 여부·비중 한도 제외 · 현재 대상 종목(생존 편향)",
        "",
        "판정별 (급락일 종가 매수 가정):",
        *_summary_table(df, "verdict", BT_HORIZONS, VERDICTS),
        "",
        "패닉 성격별:",
        *_summary_table(df, "profile", BT_HORIZONS, {}),
        "",
        f"* 파일: {out_path.name}",
    ]
    return "\n".join(lines)
