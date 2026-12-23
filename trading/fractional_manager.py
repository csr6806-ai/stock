"""분할 매매 상태 관리 — 종목별 n분할 매수·매도 진행률을 config/data/fractional_state.json 에 영구 저장.

  buy_step      : 체결 확인된 분할 매수 회차 (0~EXTENDED_BUY_MAX_STEP).
                  기본 MAX_STEP(3) 완료 시 추가 매수 차단. 단 평가금액 ≤SMALL_HOLDING_KRW 이면
                  EXTENDED_BUY_MAX_STEP(7)까지 추가 매수 허용.
  sell_step     : 체결 확인된 분할 매도 회차. MAX_STEP 도달·전량 매도 체결이면 종목 키 삭제(초기화)
  target_budget : 1차 진입 때 정한 총 타겟 예산 — n차 집행액 = 타겟 예산의 1/MAX_STEP (마지막 회차는 나머지 전부)
  sell_base_qty : 1차 분할 매도 직전 보유 수량 — n차 매도 수량 = 기준 수량의 1/MAX_STEP 누적분
  pending       : 접수됐지만 체결 확인 전인 주문 (체결 시 반영할 단계 포함)

단계는 주문 '접수'가 아니라 '체결' 확인 직후에만 올린다.
  키움 REST 에는 OpenAPI+ 의 OnReceiveChejanData 이벤트가 없어, 접수된 주문번호를 pending 으로 저장하고
  백그라운드 스레드가 FILL_POLL_SEC 마다 ka10076(체결요청)으로 그 주문번호의 체결 수량을 확인한다.
  체결 수량 > 0 이 확인되면 즉시 단계 반영 · 접수일이 지난 주문(ka10076 은 당일만 조회)은 잔고 증감으로 판정.
파일 접근은 모듈 RLock 으로 직렬화하고, 임시 파일에 쓴 뒤 os.replace 로 교체해 중간 상태가 남지 않게 한다.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from telegram.tel_send import send_message
from utils.formatters import abs_int
from utils.stock_blacklist import normalize_stk_cd

MAX_STEP = 3
# 기본 3분할 완료 후에도 평가금액이 이 금액 이하면 추가 매수 허용 (총 상한 EXTENDED_BUY_MAX_STEP)
SMALL_HOLDING_KRW = 5_000_000
EXTENDED_BUY_MAX_STEP = 7
FILL_POLL_SEC = 5
QUERY_INTERVAL_SEC = 0.3  # 키움 조회 TR 연속 호출 간격
RECONCILE_GRACE_MIN = 10  # 체결 직후 잔고 반영 지연을 감안해 이 시간 안에 갱신된 종목은 정리하지 않음
STEP_ICONS = ("[0/3]", "[1/3]", "[2/3]", "[3/3]")
SIDE_BUY = "buy"
SIDE_SELL = "sell"


def buy_cap_for_holding(position_krw: int) -> int:
    """보유 평가금액 기준 매수 회차 상한. 소액(≤500만원)이면 7, 아니면 기본 3."""
    try:
        krw = int(position_krw or 0)
    except (TypeError, ValueError):
        krw = 0
    if 0 < krw <= SMALL_HOLDING_KRW:
        return EXTENDED_BUY_MAX_STEP
    return MAX_STEP


def is_buy_maxed(buy_step: int, *, position_krw: int = 0) -> bool:
    """buy_step 이 보유금액 기준 상한에 도달했는지."""
    try:
        step = int(buy_step or 0)
    except (TypeError, ValueError):
        step = 0
    return step >= buy_cap_for_holding(position_krw)


def position_notional_krw(pos: object | None) -> int:
    """Position/잔고 행에서 평가금액(없으면 매입·수량×가격)을 원 단위로."""
    if pos is None:
        return 0
    for key in ("evaluation", "purchase"):
        try:
            v = int(getattr(pos, key, 0) or 0)
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
    try:
        qty = int(getattr(pos, "qty", 0) or 0)
        px = int(getattr(pos, "price", 0) or getattr(pos, "avg_price", 0) or 0)
        return max(0, qty * px)
    except (TypeError, ValueError):
        return 0

_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "fractional_state.json"
_lock = threading.RLock()


@dataclass
class PendingOrder:
    ord_no: str
    side: str  # buy | sell
    qty: int
    to_step: int  # 체결 확인 시 반영할 단계
    held_before: int  # 주문 직전 보유 수량 (접수일이 지난 주문 판정용)
    placed_at: str
    full: bool = False  # 전량 매도 — 체결 시 상태 초기화


@dataclass
class FractionalState:
    stock_code: str
    stock_name: str = ""
    buy_step: int = 0
    sell_step: int = 0
    target_budget: int = 0
    sell_base_qty: int = 0
    last_updated: str = ""
    last_buy_day: str = ""  # 마지막 분할 매수 체결일 YYYY-MM-DD. 같은 날 다음 회차 차단
    last_buy_at: str = ""  # 마지막 분할 매수 체결 시각. 총점 70점 초과 종목의 오전·오후 구분
    pending: list[PendingOrder] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.stock_name}({self.stock_code})" if self.stock_name else self.stock_code

    @property
    def buy_maxed(self) -> bool:
        """보유금액 모를 때 기본 3분할 기준. 소액 연장은 is_buy_blocked(position_krw) 사용."""
        return self.buy_step >= MAX_STEP

    def is_buy_blocked(self, position_krw: int = 0) -> bool:
        """평가금액 기준 추가 매수 차단 여부 (소액이면 최대 7회)."""
        return is_buy_maxed(self.buy_step, position_krw=position_krw)

    def has_pending(self, side: str | None = None) -> bool:
        return any(side is None or p.side == side for p in self.pending)

    @property
    def idle(self) -> bool:
        return not self.buy_step and not self.sell_step and not self.pending


@dataclass(frozen=True)
class SellPlan:
    qty: int  # 이번 매도 수량 (0 = 누적 목표 이미 달성)
    step_from: int
    step_to: int
    base_qty: int
    held_qty: int = 0
    target: int = 0  # 점수 판정 누적 목표 회차 (n/MAX_STEP 까지 매도)

    @property
    def full(self) -> bool:
        return self.qty > 0 and (self.step_to >= MAX_STEP or self.qty >= self.held_qty)

    @property
    def satisfied(self) -> bool:
        return self.qty <= 0

    @property
    def sold_qty(self) -> int:
        """기준 수량 대비 이미 매도된 수량 (실제 잔고 기준)."""
        return max(self.base_qty - self.held_qty, 0)

    @property
    def remaining(self) -> int:
        return max(self.held_qty - self.qty, 0)


def step_icon(step: int) -> str:
    if step <= 0:
        return STEP_ICONS[0]
    if step >= MAX_STEP:
        return STEP_ICONS[-1]
    return STEP_ICONS[min(step, len(STEP_ICONS) - 2)]


def badge(step: int, side: str = "매수", *, max_step: int | None = None) -> str:
    """'[1/3 매수 완료]' 형식 진행률 뱃지. max_step 미지정 시 기본 3."""
    ms = MAX_STEP if max_step is None else max(1, int(max_step))
    return f"[{int(step)}/{ms} {side} 완료]"


def tranche_amount(target_budget: int, step: int) -> int:
    """step(0부터) 회차 집행액 = 타겟 예산의 1/MAX_STEP. 회차 합계가 타겟 예산과 정확히 같도록 누적 차분으로 계산."""
    step = min(max(step, 0), MAX_STEP - 1)
    return target_budget * (step + 1) // MAX_STEP - target_budget * step // MAX_STEP


def clamp_followup_target(
    stored_target: int,
    step: int,
    fresh_cap: int,
    *,
    max_step: int = MAX_STEP,
) -> tuple[int, int, int]:
    """2·3차 분할 매수 타겟 하향 재클램프.

    returns (new_target, this_tranche, prev_target)
    - 1차(step<=0) 또는 저장 타겟 없음: new_target = fresh_cap, 일반 tranche
    - 2·3차: new_target = min(stored, fresh_cap) 만 허용(상향 금지)
      이미 집행분(already = stored*step/max_step)을 반영해
      this_tranche = max(0, min(desired_cum - already, new_target - already))
      desired_cum = new_target * (step+1) / max_step
    """
    step = max(0, int(step))
    stored = max(0, int(stored_target))
    cap = max(0, int(fresh_cap))
    ms = max(1, int(max_step))

    if step <= 0 or stored <= 0:
        target = cap
        return target, tranche_amount(target, 0), stored

    if cap >= stored:
        return stored, tranche_amount(stored, step), stored

    new_target = cap
    already = stored * step // ms
    desired_cum = new_target * (step + 1) // ms
    tranche = max(0, min(desired_cum - already, new_target - already))
    return new_target, tranche, stored


def _share(base: int, step: int) -> int:
    """기준 수량의 step/MAX_STEP (반올림)."""
    return (2 * base * step + MAX_STEP) // (2 * MAX_STEP)


def sell_plan(held_qty: int, state: FractionalState | None, target: int) -> SellPlan:
    """점수 판정 누적 목표(기준 수량의 target/MAX_STEP 매도)까지 남은 이번 매도 수량.

    이미 판 수량은 실제 잔고(기준 수량 − 보유)로 계산 — 목표에 이미 도달했으면 qty 0 (추가 매도 없음).
    기준 수량보다 보유가 많아졌으면(분할 매도 뒤 추가 매수) 현재 보유를 기준으로 새로 센다.
    """
    step = min(state.sell_step, MAX_STEP) if state else 0
    base = state.sell_base_qty if state and step and state.sell_base_qty else 0
    if base < held_qty:
        base, step = held_qty, 0
    to = min(MAX_STEP, max(1, target))
    if to >= MAX_STEP:
        return SellPlan(held_qty, step, MAX_STEP, base, held_qty, to)
    qty = min(held_qty, _share(base, to) - (base - held_qty))
    if qty <= 0:
        if step:
            return SellPlan(0, step, step, base, held_qty, to)
        qty = min(held_qty, 1)  # 첫 회차 최소 1주
    return SellPlan(qty, step, MAX_STEP if qty >= held_qty else to, base, held_qty, to)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


HIGH_SCORE_SPLIT_OVER = 70  # 총점이 이 점수를 넘으면 오전·오후 각 1회
SPLIT_PM_HOUR = 12  # 12:00부터 오후
_SESSION_UNKNOWN = "?"


def buy_session(when: datetime | None = None) -> str:
    """오전은 12:00 전, 오후는 12:00부터."""
    moment = when or datetime.now()
    return "오전" if moment.hour < SPLIT_PM_HOUR else "오후"


def _session_from_stamp(stamp: str) -> str | None:
    text = str(stamp or "").strip()
    if len(text) < 13 or text[10] not in (" ", "T"):
        return None
    try:
        hour = int(text[11:13])
    except ValueError:
        return None
    if hour < 0 or hour > 23:
        return None
    return "오전" if hour < SPLIT_PM_HOUR else "오후"


def high_score_split(score: int | float | None) -> bool:
    try:
        return score is not None and int(score) > HIGH_SCORE_SPLIT_OVER
    except (TypeError, ValueError):
        return False


def split_buy_done_today(
    code: str,
    state: FractionalState | None = None,
    *,
    today: str | None = None,
    held: bool | None = None,
    score: int | float | None = None,
    now: datetime | None = None,
) -> bool:
    """보유 중인 종목의 오늘 분할 매수가 이번 회차를 막으면 True.

    기본은 하루 1회. 총점이 70점을 넘으면 오전 1회·오후 1회까지 허용한다.
    전량 매도되어 보유가 없으면(held=False) 당일 재진입을 막지 않는다.
    """
    return bool(split_buy_skip_reason(code, state, today=today, held=held, score=score, now=now))


def split_buy_skip_reason(
    code: str,
    state: FractionalState | None = None,
    *,
    today: str | None = None,
    held: bool | None = None,
    score: int | float | None = None,
    now: datetime | None = None,
) -> str:
    """이번 분할 매수를 막는 사유. 막을 이유가 없으면 빈 문자열."""
    if held is False:
        return ""
    moment = now or datetime.now()
    day = (today or moment.strftime("%Y-%m-%d"))[:10]
    sessions = _today_buy_sessions(code, state, day)
    if not sessions:
        return ""
    if not high_score_split(score):
        return "당일 분할 매수 완료 — 다음 회차는 다음 거래일"
    if _SESSION_UNKNOWN in sessions or len(sessions) >= 2:
        return "당일 분할 매수 완료 — 다음 회차는 다음 거래일"
    current = buy_session(moment)
    if current not in sessions:
        return ""
    if current == "오전" and "오후" not in sessions:
        return "오전 분할 매수 완료 — 총점 70점 초과는 오후 1회 추가"
    return "당일 분할 매수 완료 — 다음 회차는 다음 거래일"


def _today_buy_sessions(code: str, state: FractionalState | None, day: str) -> set[str]:
    """오늘 매수가 있었던 오전·오후. 시각을 모르면 하루 1회로 막기 위해 '?' 를 넣는다."""
    norm = normalize_stk_cd(code)
    sessions = set(_today_buy_times(day).get(norm, ()))
    if state is not None and str(state.last_buy_day or "")[:10] == day:
        last_at = str(getattr(state, "last_buy_at", "") or "")
        stamped = _session_from_stamp(last_at)
        if stamped and last_at.startswith(day):
            sessions.add(stamped)
        elif not sessions:
            sessions.add(_SESSION_UNKNOWN)
    elif not sessions and norm in _today_buy_codes(day):
        sessions.add(_SESSION_UNKNOWN)
    return sessions


def _today_buy_times(day: str) -> dict[str, set[str]]:
    """당일 체결 CSV 의 종목별 매수 오전·오후."""
    import csv

    from utils.trade_log_paths import existing_logs_for_day

    found: dict[str, set[str]] = {}
    stamp = day.replace("-", "")
    for path in existing_logs_for_day(stamp):
        try:
            with path.open(encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    side = str(row.get("매수매도") or "")
                    if "매수" not in side:
                        continue
                    code = normalize_stk_cd(str(row.get("종목코드") or ""))
                    session = _session_from_stamp(str(row.get("체결시간") or ""))
                    if not code:
                        continue
                    bucket = found.setdefault(code, set())
                    bucket.add(session or _SESSION_UNKNOWN)
        except OSError:
            continue
    return found


def _today_buy_codes(day: str) -> set[str]:
    """당일 체결 CSV 의 매수 종목. 재시작·구 상태 파일에도 하루 1회를 맞춘다."""
    return set(_today_buy_times(day))


def _notify(text: str) -> None:
    print(text, flush=True)
    try:
        send_message(text)
    except Exception as exc:
        print(f"[fractional] 텔레그램 전송 실패: {exc}", flush=True)


class FractionalOrderManager:
    """종목별 분할 매매 상태 저장소 + 체결 확인 스레드. 모든 파일 접근은 _lock 안에서만 한다."""

    def __init__(self, path: Path = _FILE) -> None:
        self.path = path
        self._thread: threading.Thread | None = None
        self._resume_day: str = ""

    # ------------------------------------------------------------------ 저장소

    def _load(self) -> dict[str, FractionalState]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[fractional] 상태 파일 읽기 실패 (빈 상태로 시작): {exc}", flush=True)
            return {}
        states: dict[str, FractionalState] = {}
        for code, raw in (data.items() if isinstance(data, dict) else []):
            if not isinstance(raw, dict):
                continue
            try:
                pending = [PendingOrder(**p) for p in raw.get("pending") or []]
                states[code] = FractionalState(
                    stock_code=code,
                    stock_name=str(raw.get("stock_name") or ""),
                    buy_step=int(raw.get("buy_step") or 0),
                    sell_step=int(raw.get("sell_step") or 0),
                    target_budget=int(raw.get("target_budget") or 0),
                    sell_base_qty=int(raw.get("sell_base_qty") or 0),
                    last_updated=str(raw.get("last_updated") or ""),
                    last_buy_day=str(raw.get("last_buy_day") or "")[:10],
                    last_buy_at=str(raw.get("last_buy_at") or ""),
                    pending=pending,
                )
            except (TypeError, ValueError):
                continue
        return states

    def _save(self, states: dict[str, FractionalState]) -> None:
        payload = {
            code: {k: v for k, v in asdict(s).items() if k != "stock_code"}
            for code, s in sorted(states.items())
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def get(self, code: str) -> FractionalState | None:
        with _lock:
            return self._load().get(normalize_stk_cd(code))

    def snapshot(self) -> dict[str, FractionalState]:
        with _lock:
            return self._load()

    def reset(self, code: str, reason: str = "") -> FractionalState | None:
        code = normalize_stk_cd(code)
        with _lock:
            states = self._load()
            state = states.pop(code, None)
            if state:
                self._save(states)
        if state and reason:
            print(f"[fractional] {state.label} 분할 상태 초기화: {reason}", flush=True)
        return state

    def reconcile(self, held_codes: set[str]) -> list[str]:
        """보유에 없고 매수 체결 대기만 없는 종목(전량 매도 등) 상태를 정리. 정리한 종목 라벨 목록."""
        cutoff = (datetime.now() - timedelta(minutes=RECONCILE_GRACE_MIN)).isoformat(timespec="seconds")
        removed = []
        with _lock:
            states = self._load()
            for code, s in list(states.items()):
                if s.has_pending(SIDE_BUY):
                    continue
                if code in held_codes:
                    if s.idle:
                        del states[code]
                        removed.append(s.label)
                    continue
                # 매수 체결 직후 잔고 반영이 늦을 때만 짧게 유지. 매도 대기·전량 청산은 바로 초기화.
                recent_buy_lag = (
                    s.buy_step > 0
                    and s.sell_step == 0
                    and not s.has_pending(SIDE_SELL)
                    and bool(s.last_updated)
                    and s.last_updated >= cutoff
                )
                if recent_buy_lag:
                    continue
                del states[code]
                removed.append(s.label)
            if removed:
                self._save(states)
        if removed:
            print(f"[fractional] 보유 해제 종목 분할 상태 정리: {', '.join(removed)}", flush=True)
        return removed

    # ------------------------------------------------------------------ 주문 접수 등록

    def register_buy(
        self, code: str, name: str, ord_no: str, qty: int, *, to_step: int, target_budget: int, held_before: int
    ) -> None:
        """매수 접수 직후 호출. 단계는 올리지 않고 체결 대기 주문으로만 저장."""
        code = normalize_stk_cd(code)
        with _lock:
            states = self._load()
            s = states.get(code) or FractionalState(code, name)
            s.stock_name = name or s.stock_name
            tb = max(0, int(target_budget))
            if tb > 0:
                if s.buy_step == 0 or s.target_budget <= 0:
                    s.target_budget = tb
                elif tb < s.target_budget:
                    # 2·3차 하향 재클램프 반영 (상향은 무시)
                    s.target_budget = tb
            s.pending.append(
                PendingOrder(
                    ord_no,
                    SIDE_BUY,
                    qty,
                    min(max(0, int(to_step)), EXTENDED_BUY_MAX_STEP),
                    held_before,
                    _now(),
                )
            )
            s.last_updated = _now()
            states[code] = s
            self._save(states)
        self.ensure_running()

    def set_target_budget(self, code: str, target_budget: int, *, down_only: bool = True) -> int:
        """분할 매수 타겟 예산 갱신. down_only=True 면 하향만. 저장 후 최종 타겟 반환."""
        code = normalize_stk_cd(code)
        tb = max(0, int(target_budget))
        with _lock:
            states = self._load()
            s = states.get(code)
            if s is None:
                return 0
            if down_only and s.target_budget > 0 and tb > s.target_budget:
                return s.target_budget
            if tb <= 0:
                return s.target_budget
            if s.target_budget != tb:
                s.target_budget = tb
                s.last_updated = _now()
                states[code] = s
                self._save(states)
            return s.target_budget

    def register_sell(
        self,
        code: str,
        name: str,
        ord_no: str,
        qty: int,
        *,
        to_step: int,
        held_before: int,
        base_qty: int = 0,
        full: bool = False,
        create: bool = True,
    ) -> None:
        """매도 접수 직후 호출. create=False 면 분할 상태가 없는 종목은 무시 (예: 자동 손절 전량 매도)."""
        code = normalize_stk_cd(code)
        with _lock:
            states = self._load()
            s = states.get(code)
            if s is None:
                if not create:
                    return
                s = FractionalState(code, name)
            s.stock_name = name or s.stock_name
            if base_qty and (not s.sell_step or base_qty > s.sell_base_qty):
                s.sell_step, s.sell_base_qty = 0, base_qty  # 새 분할 매도 사이클
            s.pending.append(
                PendingOrder(ord_no, SIDE_SELL, qty, min(to_step, MAX_STEP), held_before, _now(), full or to_step >= MAX_STEP)
            )
            s.last_updated = _now()
            states[code] = s
            self._save(states)
        self.ensure_running()

    # ------------------------------------------------------------------ 체결 반영

    def _apply_fill(self, code: str, ord_no: str, filled_qty: int, source: str) -> None:
        """체결 확인된 주문을 pending 에서 빼고 단계 반영 (이미 반영됐으면 무시)."""
        msg = ""
        with _lock:
            states = self._load()
            s = states.get(code)
            order = next((p for p in s.pending if p.ord_no == ord_no), None) if s else None
            if s is None or order is None:
                return
            s.pending.remove(order)
            s.last_updated = _now()
            if order.side == SIDE_BUY:
                s.buy_step = max(s.buy_step, order.to_step)
                filled_at = datetime.now()
                s.last_buy_day = filled_at.strftime("%Y-%m-%d")
                s.last_buy_at = filled_at.isoformat(timespec="seconds")
                if s.sell_step:
                    s.sell_step, s.sell_base_qty = 0, 0  # 분할 매도 도중 다시 매수했으면 매도 진행률은 새로 센다
                msg = "\n".join([
                    "====================",
                    "[1] 분할 매수 체결 (Fractional Buy)",
                    "====================",
                    f"* 종목: {s.label}",
                    f"* 체결 수량: {filled_qty:,}주",
                    f"* 단계: {badge(s.buy_step, max_step=(EXTENDED_BUY_MAX_STEP if s.buy_step > MAX_STEP else MAX_STEP))}",
                    f"* 출처: {source} · 주문번호 {ord_no}",
                ])
                if s.buy_step >= EXTENDED_BUY_MAX_STEP:
                    msg += (
                        f"\n> {EXTENDED_BUY_MAX_STEP}/{EXTENDED_BUY_MAX_STEP} 완료: "
                        "다음 auto buy 에서 추가 매수를 차단합니다."
                    )
                elif s.buy_step >= MAX_STEP:
                    msg += (
                        f"\n> 기본 {MAX_STEP}/{MAX_STEP} 완료 — 평가금액 "
                        f"{SMALL_HOLDING_KRW // 10_000}만원 이하면 "
                        f"최대 {EXTENDED_BUY_MAX_STEP}회까지 추가 매수 가능"
                    )
            elif order.full:
                del states[code]
                msg = "\n".join([
                    "====================",
                    "[1] 분할 매도 체결 (Fractional Sell)",
                    "====================",
                    f"* 종목: {s.label}",
                    f"* 체결 수량: {filled_qty:,}주",
                    f"* 단계: {badge(MAX_STEP, '매도')}",
                    f"* 출처: {source} · 주문번호 {ord_no}",
                    "> 전량 매도로 분할 매매 상태를 초기화했습니다.",
                ])
            else:
                s.sell_step = max(s.sell_step, order.to_step)
                msg = "\n".join([
                    "====================",
                    "[1] 분할 매도 체결 (Fractional Sell)",
                    "====================",
                    f"* 종목: {s.label}",
                    f"* 체결 수량: {filled_qty:,}주",
                    f"* 단계: {badge(s.sell_step, '매도')}",
                    f"* 출처: {source} · 주문번호 {ord_no}",
                ])
            self._save(states)
        from trading.portfolio_manager import invalidate_portfolio

        invalidate_portfolio()
        _notify(msg)

    def _drop_order(self, code: str, ord_no: str) -> None:
        """미체결로 끝난 주문 제거 (단계 변화 없음). 진행 단계가 없는 빈 상태면 키도 삭제."""
        with _lock:
            states = self._load()
            s = states.get(code)
            order = next((p for p in s.pending if p.ord_no == ord_no), None) if s else None
            if s is None or order is None:
                return
            s.pending.remove(order)
            if s.idle:
                del states[code]
            else:
                s.last_updated = _now()
            self._save(states)
        side = "매수" if order.side == SIDE_BUY else "매도"
        _notify(f"[SKIP] 분할 {side} 미체결 — {s.label} 주문번호 {ord_no} 가 체결되지 않아 분할 단계를 올리지 않았습니다.")

    def _pending_orders(self) -> list[tuple[str, PendingOrder]]:
        with _lock:
            return [(code, p) for code, s in self._load().items() for p in s.pending]

    @staticmethod
    def _filled_today(host: str, code: str, order: PendingOrder) -> int:
        """ka10076 당일 체결 내역에서 주문번호의 체결 수량 합. 조회 실패면 -1."""
        filled, _open_qty = FractionalOrderManager._fill_progress(host, code, order)
        return filled

    @staticmethod
    def _fill_progress(host: str, code: str, order: PendingOrder) -> tuple[int, int]:
        """(체결 수량, 미체결 수량). 조회 실패면 (-1, 0).

        미체결 수량이 응답에 없으면 주문 수량 − 체결 수량으로 본다.
        """
        from api.ka10076 import fn_ka10076
        from utils.order_session import is_mock

        result = fn_ka10076(
            host, stk_cd=code, sell_tp="2" if order.side == SIDE_BUY else "1", stex_tp="1" if is_mock() else "0"
        )
        if result.get("return_code") not in (0, "0", None):
            print(f"[fractional] {code} 체결 조회 실패: {result.get('return_msg')}", flush=True)
            return -1, 0
        target = order.ord_no.lstrip("0")
        rows = [r for r in result.get("cntr") or [] if str(r.get("ord_no", "")).lstrip("0") == target]
        filled = sum(abs_int(r.get("cntr_qty")) for r in rows)
        open_vals = [abs_int(r.get("oso_qty")) for r in rows if str(r.get("oso_qty") or "").strip() != ""]
        if open_vals:
            open_qty = max(open_vals)
        elif filled <= 0:
            open_qty = max(0, int(order.qty or 0))
        else:
            open_qty = max(0, int(order.qty or 0) - filled)
        return filled, open_qty

    @staticmethod
    def _held_qty(host: str, code: str) -> int | None:
        from trading.portfolio_manager import get_portfolio

        try:
            pos = get_portfolio(host, refresh=True).position(code)
        except Exception as exc:
            print(f"[fractional] 잔고 조회 실패: {exc}", flush=True)
            return None
        return pos.qty if pos else 0

    def check_fills_once(self, host: str) -> None:
        today = datetime.now().date().isoformat()
        for idx, (code, order) in enumerate(self._pending_orders()):
            if idx:
                time.sleep(QUERY_INTERVAL_SEC)
            if order.placed_at[:10] < today:
                held = self._held_qty(host, code)
                if held is None:
                    continue
                moved = held > order.held_before if order.side == SIDE_BUY else held < order.held_before
                if moved:
                    self._apply_fill(code, order.ord_no, abs(held - order.held_before), "잔고 변화 확인")
                else:
                    self._drop_order(code, order.ord_no)
                    if order.side == SIDE_BUY and int(order.held_before or 0) <= 0:
                        try:
                            from trading.entry_guard import release_entry

                            release_entry(code)
                        except Exception as exc:
                            print(f"[fractional] 진입 기록 해제 실패: {exc}", flush=True)
                continue
            filled, open_qty = self._fill_progress(host, code, order)
            if filled < 0:
                continue
            # 매수는 잔량이 남아 있으면 일부 체결만으로 단계를 올리지 않는다.
            if order.side == SIDE_BUY and filled < int(order.qty or 0) and open_qty > 0:
                continue
            if filled > 0:
                self._apply_fill(code, order.ord_no, filled, "체결 확인")
            elif order.side == SIDE_BUY and open_qty == 0:
                held_before = int(order.held_before or 0)
                self._drop_order(code, order.ord_no)
                if held_before <= 0:
                    try:
                        from trading.entry_guard import release_entry

                        release_entry(code)
                    except Exception as exc:
                        print(f"[fractional] 진입 기록 해제 실패: {exc}", flush=True)

    # ------------------------------------------------------------------ 체결 확인 스레드

    def _run(self) -> None:
        from utils import session

        print(f"[fractional] 분할 주문 체결 확인 시작 ({FILL_POLL_SEC}초 주기)", flush=True)
        while True:
            with _lock:
                if not self._pending_orders():
                    self._thread = None  # 종료 확정 후 등록된 주문은 ensure_running 이 새 스레드로 받는다
                    break
            host = session.get_host_url()
            if host and session.is_logged_in():
                try:
                    self.check_fills_once(host)
                except Exception as exc:
                    print(f"[fractional] 체결 확인 중 오류 (계속): {exc}", flush=True)
            time.sleep(FILL_POLL_SEC)
        print("[fractional] 체결 대기 주문 없음 → 체결 확인 종료", flush=True)

    def ensure_running(self) -> None:
        with _lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="fractional_fill", daemon=True)
            self._thread.start()

    def resume(self, *, force: bool = False) -> str | None:
        """평일 장중에만 상태 복원·체결 확인을 재개한다.

        장 마감·주말에는 동작하지 않는다. 야간 기동 분은 exit_scheduler 가
        장 개시 직후 한 번 더 호출한다. 같은 날 중복 안내는 생략한다.
        """
        from utils.market_hours import is_weekday_session

        today = datetime.now().date().isoformat()
        if not is_weekday_session():
            print(
                "[fractional] 장 마감·휴장 — 분할 매매 상태 복원 생략 (평일 장 개시 시 스케줄러가 시작)",
                flush=True,
            )
            return None
        if not force and self._resume_day == today:
            if any(s.pending for s in self.snapshot().values()):
                self.ensure_running()
            return None
        states = self.snapshot()
        if not states:
            return None
        if any(s.pending for s in states.values()):
            self.ensure_running()
        self._resume_day = today
        return f"[OK] 분할 매매 상태 복원 ({len(states)}종목): " + ", ".join(
            f"{s.label} 매수 {s.buy_step}/{MAX_STEP}"
            + (f"·매도 {s.sell_step}/{MAX_STEP}" if s.sell_step else "")
            + (" (체결 대기)" if s.pending else "")
            for s in states.values()
        )


manager = FractionalOrderManager()
