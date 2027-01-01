"""자동 청산 감시 큐 — 손절·1/2차 익절·동적 트레일링 (trading/exit_policy.py 정책).

매수 주문이 접수되면(auto buy·watch buy·텔레그램 buy·jggs·패닉 추매) 종목별 청산 계획과 함께
config/data/auto_stops.json 에 등록된다. exit_policy.cover_all_holdings 가 켜져 있으면 감시 시작 시와
SYNC_SEC 마다 잔고를 대조해 등록 안 된 보유 종목(블랙리스트 제외)도 평단 기준으로 자동 등록한다.
장 시간(mkhr) 동안 POLL_INTERVAL_SEC 마다 kt00004 보유 현재가를 한 번에 조회해

  하한선(평단 −7%) 이하            → 확인 없이 즉시 등록 수량 전량 시장가 매도
  손절가 이하 (장 초반 09:10 전 유예) → confirm_sec(60초) 연속 이탈 확인 후 전량 시장가 매도
  1차 익절가 이상 (stage 0)        → 기준 수량 1/3 매도, 손절가를 본전(평단 +0.3%)으로 올리고 트레일링 시작
  2차 익절가 이상 (stage 1)        → final_take_mode=partial_trail 이면 1/3·트레일 / full 이면 잔량 전량
  stage ≥ 1                      → 손절가 = max(현 손절가, 본전, 고점 × (1 − 동적 트레일링 폭)) 로 래칫 상향
  stage == 0                     → 매 틱 high_water·low_water(MFE/MAE) 갱신
                                   · pre_tp1_protect: TP1 목표폭의 80% 이상 도달 시 원 손절폭 ½로 상향 래칫

  pending : 접수 후 아직 보유에 안 잡힘 → 체결되면 held 로 전환, 등록일이 지나도록 미체결이면 해제
  held    : 보유 중 → 위 규칙으로 매도 / 다른 경로로 전량 매도돼 보유에서 사라지면 해제

WebSocket 0B 시세 구독은 trst 가 단독 사용하므로 REST 폴링으로 감시한다.
이 큐에 있는 종목은 stls(익절·손절)·trst(트레일링) 감시에서 제외해 이중 매도를 막는다.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path

from telegram.tel_send import send_message
from trading import exit_policy
from utils.formatters import abs_int
from utils.stock_blacklist import normalize_stk_cd

POLL_INTERVAL_SEC = 3
SELL_RETRY_SEC = 30
SYNC_SEC = 60
STRATEGY_TAG = "auto_stop"
STATUS_PENDING = "pending"
STATUS_HELD = "held"

_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "auto_stops.json"
_lock = threading.RLock()
_thread: threading.Thread | None = None
_last_sync = 0.0
_resume_day: str = ""  # 당일 감시 재개·안내를 한 번만


@dataclass
class StopEntry:
    stk_cd: str
    stk_nm: str
    qty: int
    stop_price: int
    entry_price: int
    ord_no: str
    registered_at: str
    status: str = STATUS_PENDING
    retry_at: float = 0.0
    hard_floor: int = 0
    tp1: int = 0
    tp2: int = 0
    stage: int = 0  # 0 = 익절 전 · 1 = 1차 익절(본전 손절·트레일링) · 2 = 2차 익절
    base_qty: int = 0  # 익절 1/3 계산 기준 수량
    high_water: int = 0
    last_price: int = 0  # 최근 조회 현재가. 대시보드 개요 수익률에 쓴다
    low_water: int = 0  # stage 0부터 MAE 추적 (구 JSON 키 없으면 0)
    initial_stop: int = 0  # Pre-TP1 손절폭 기준(원 손절가). 0이면 stop_price 로 고정
    pre_tp1_armed: bool = False  # Pre-TP1 방어 손절 상향 발동 여부
    atr_pct: float = 0.0
    breach_at: float = 0.0  # 손절가 첫 이탈 시각 (확인 대기)
    recover_at: float = 0.0  # 약한 반등 유지 시작 시각
    hysteresis_holds: int = 0  # 약한 반등으로 타이머를 보존한 횟수
    tp_breach_at: float = 0.0  # A12: tp1/tp2 첫 터치 시각 (confirm 대기)
    source: str = ""  # auto_buy · telegram · jggs · sync 등

    @property
    def label(self) -> str:
        return f"{self.stk_nm}({self.stk_cd})"

    @property
    def stage_text(self) -> str:
        return ("익절 전", "1차 익절 완료·트레일링", "2차 익절 완료·트레일링")[min(self.stage, 2)]


_FIELD_NAMES = {f.name for f in fields(StopEntry)}


def _load() -> dict[str, StopEntry]:
    if not _FILE.exists():
        return {}
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    entries: dict[str, StopEntry] = {}
    for raw in data.get("items", []) if isinstance(data, dict) else []:
        try:
            entry = StopEntry(**{k: v for k, v in raw.items() if k in _FIELD_NAMES})
        except TypeError:
            continue
        entries[entry.stk_cd] = entry
    return entries


def _save(entries: dict[str, StopEntry]) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"items": [asdict(e) for e in entries.values()]}
    _FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _apply_plan(entry: StopEntry, plan: exit_policy.ExitPlan) -> None:
    entry.stop_price = plan.stop
    entry.hard_floor = plan.hard_floor
    entry.tp1, entry.tp2 = plan.tp1, plan.tp2
    entry.atr_pct = plan.atr_pct
    entry.stage = 0
    entry.high_water = 0
    entry.low_water = 0
    entry.initial_stop = plan.stop
    entry.pre_tp1_armed = False
    entry.breach_at = 0.0
    entry.recover_at = 0.0
    entry.hysteresis_holds = 0
    entry.tp_breach_at = 0.0


def _merge_scale_in(prev: StopEntry, plan: exit_policy.ExitPlan, *, add_qty: int, entry_price: int, ord_no: str, stk_nm: str, source: str) -> StopEntry:
    """추매 시 stage·고점·본전 래칫 보존. stop 은 기존보다 낮아지지 않음."""
    old_stage = prev.stage
    old_hw = prev.high_water
    old_lw = prev.low_water
    old_stop = prev.stop_price
    old_initial = prev.initial_stop or old_stop
    old_armed = prev.pre_tp1_armed
    old_base = prev.base_qty or prev.qty
    prev.qty = prev.qty + add_qty
    prev.entry_price = entry_price
    prev.ord_no = ord_no or prev.ord_no
    if stk_nm:
        prev.stk_nm = stk_nm
    if source:
        prev.source = source
    # 본전 래칫 후퇴 금지 · 새 계획 손절과 비교해 높은 쪽
    prev.stop_price = max(old_stop, plan.stop)
    prev.hard_floor = max(prev.hard_floor, plan.hard_floor)
    prev.tp1, prev.tp2 = plan.tp1, plan.tp2
    prev.atr_pct = plan.atr_pct
    prev.stage = old_stage
    prev.high_water = max(old_hw, 0)
    prev.low_water = old_lw
    prev.initial_stop = old_initial if old_initial > 0 else plan.stop
    prev.pre_tp1_armed = old_armed
    # stage>=1 이면 tp1 재트리거 없음(decide 가 stage==0 만 tp1). base_qty 유지로 익절 분량 팽창 방지
    if old_stage >= 1:
        prev.base_qty = old_base
    else:
        prev.base_qty = prev.qty
    return prev


def _update_mfe_mae(entry: StopEntry, price: int) -> None:
    """전 구간(stage 0 포함) high_water·low_water 갱신."""
    if price <= 0:
        return
    base_hw = entry.high_water or entry.entry_price or price
    entry.high_water = max(base_hw, price)
    entry.last_price = price
    if entry.low_water <= 0:
        entry.low_water = price
    else:
        entry.low_water = min(entry.low_water, price)


def _mfe_mae_pct(entry: StopEntry) -> tuple[float, float]:
    ep = entry.entry_price or 0
    if ep <= 0:
        return 0.0, 0.0
    hw = entry.high_water or ep
    lw = entry.low_water or ep
    return (hw / ep - 1.0) * 100.0, (lw / ep - 1.0) * 100.0


def capture_ratio(realized_pct: float, mfe_pct: float) -> float:
    """수익 포획률 = 실현수익률 / MFE. MFE <= 0 이면 0.0."""
    if mfe_pct is None or mfe_pct <= 0:
        return 0.0
    try:
        return float(realized_pct) / float(mfe_pct)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def _current_host() -> str | None:
    from utils import session

    return session.get_host_url()


def register_stop(
    stk_cd: str,
    stk_nm: str,
    qty: int,
    stop_price: int,
    entry_price: int,
    ord_no: str,
    *,
    plan_target: int = 0,
    atr_pct: float | None = None,
    source: str = "",
    merge_scale_in: bool = False,
) -> StopEntry:
    """매수 접수 즉시 호출.
    merge_scale_in=True 이고 기존 감시가 있으면 stage·고점·손절 래칫을 유지한 채 평단·수량만 갱신.
    아니면 수량을 합치고 청산 계획을 새 평단으로 다시 잡는다(기존 동작).
    stop_price = 추천 계획 손절가(없으면 0) — 정책 손절가와 비교해 높은 쪽을 쓴다."""
    code = normalize_stk_cd(stk_cd)
    if atr_pct is None:
        host = _current_host()
        atr_pct = exit_policy.load_atr_pct(host, code) if host else None
    plan = exit_policy.build_plan(entry_price, atr_pct, plan_stop=stop_price, plan_target=plan_target)
    with _lock:
        entries = _load()
        prev = entries.get(code)
        if prev and merge_scale_in:
            entry = _merge_scale_in(
                prev, plan, add_qty=qty, entry_price=entry_price, ord_no=ord_no, stk_nm=stk_nm, source=source
            )
            entries[code] = entry
            _save(entries)
            ensure_running()
            return entry
        entry = StopEntry(
            stk_cd=code,
            stk_nm=stk_nm,
            qty=qty,
            stop_price=plan.stop,
            entry_price=entry_price,
            ord_no=ord_no,
            registered_at=datetime.now().isoformat(timespec="seconds"),
            source=source,
        )
        _apply_plan(entry, plan)
        if prev:
            entry.qty += prev.qty
            entry.status = prev.status
        entry.base_qty = entry.qty
        entries[code] = entry
        _save(entries)
    ensure_running()
    return entry


def register_order_fill(
    host: str, stk_cd: str, stk_nm: str, qty: int, price: int, ord_no: str, *, source: str
) -> StopEntry | None:
    """텔레그램·jggs 등 일반 매수 접수 직후 호출. 보유 중이면 예상 새 평단 기준으로 계획을 다시 잡는다."""
    from trading.portfolio_manager import try_portfolio
    from utils.stock_blacklist import is_blacklisted

    code = normalize_stk_cd(stk_cd)
    if qty <= 0 or price <= 0 or is_blacklisted(code):
        return None
    portfolio = try_portfolio(host)
    pos = portfolio.position(code) if portfolio else None
    entry_price, stop_qty = price, qty
    if pos is not None and pos.qty > 0 and pos.avg_price > 0:
        entry_price = (pos.qty * pos.avg_price + qty * price) // (pos.qty + qty)
        if code not in registered_codes():
            stop_qty = pos.qty + qty
    return register_stop(code, stk_nm or code, stop_qty, 0, entry_price, ord_no, source=source)


def remove_stop(stk_cd: str) -> StopEntry | None:
    code = normalize_stk_cd(stk_cd)
    with _lock:
        entries = _load()
        entry = entries.pop(code, None)
        if entry:
            _save(entries)
    return entry


def restore_stop(entry: StopEntry) -> None:
    """remove_stop 으로 꺼낸 항목을 그대로 되돌린다 (다른 경로 매도 실패 시)."""
    with _lock:
        entries = _load()
        entries.setdefault(entry.stk_cd, entry)
        _save(entries)
    ensure_running()


def list_stops() -> list[StopEntry]:
    with _lock:
        return list(_load().values())


def registered_codes() -> set[str]:
    with _lock:
        return set(_load())


def _notify(text: str) -> None:
    print(text, flush=True)
    try:
        send_message(text)
    except Exception as exc:
        print(f"[auto_stop] 텔레그램 전송 실패: {exc}", flush=True)


@dataclass
class Held:
    qty: int
    price: int
    avg: int = 0
    name: str = ""


def _fetch_holdings(host: str) -> dict[str, Held]:
    from api.kt00004 import fn_kt00004
    from utils.account import get_api_account_number
    from utils.kt00004_fields import holdings_rows

    result = fn_kt00004(host, get_api_account_number())
    try:
        from utils.account_quotes import save_account_quotes

        save_account_quotes(result)
    except Exception as exc:
        print(f"[auto_stop] 시세 스냅샷 저장 실패: {exc}", flush=True)
    if result.get("return_code") not in (0, "0", None):
        raise RuntimeError(f"계좌 조회 실패: {result.get('return_msg')}")
    out: dict[str, Held] = {}
    for row in holdings_rows(result):
        code = normalize_stk_cd(str(row.get("stk_cd", "")))
        if code:
            out[code] = Held(
                abs_int(row.get("rmnd_qty")),
                abs_int(row.get("cur_prc")),
                abs_int(row.get("avg_prc") or row.get("buy_uv")),
                str(row.get("stk_nm") or "").strip(),
            )
    return out


# ---------------------------------------------------------------------------
# 판단 (순수 함수 — 테스트 대상)
# ---------------------------------------------------------------------------


def _tp_ready(entry: StopEntry, now: float, cfg: dict | None) -> bool:
    """A12: tp_confirm_sec 동안 터치 유지. 0이면 즉시 True."""
    need = exit_policy.tp_confirm_sec(cfg)
    if need <= 0:
        entry.tp_breach_at = 0.0
        return True
    if not entry.tp_breach_at:
        entry.tp_breach_at = now
        return False
    if now - entry.tp_breach_at < need:
        return False
    entry.tp_breach_at = 0.0
    return True


def decide(entry: StopEntry, price: int, held_qty: int, now: float, opening: bool, cfg: dict | None = None):
    """엔트리 상태를 갱신하고 (사유, 수량) 또는 None 을 돌려준다.
    사유: hard(하한선) · stop(손절) · trail(트레일링·본전) · tp1 · tp2. tp 수량 0 = 매도 없이 단계만 올림."""
    qty = min(entry.qty, held_qty)
    if qty <= 0 or price <= 0:
        return None
    try:
        from trading.condition_strategy import evaluate_hold_expiry, load_position_strategy_meta

        meta = load_position_strategy_meta().get(str(getattr(entry, "stk_cd", "") or ""))
        if isinstance(meta, dict):
            should_exit, _reason, _force = evaluate_hold_expiry(
                meta, datetime.now().date(), datetime.now().strftime("%H:%M")
            )
            if should_exit:
                return "hold_expiry", qty
    except Exception as exc:
        print(f"[auto_stop] 보유 기한 점검 생략: {exc}", flush=True)
    if entry.hard_floor and price <= entry.hard_floor:
        return "hard", qty
    _update_mfe_mae(entry, price)
    if entry.stage == 0 and entry.tp1 > entry.entry_price:
        if not entry.initial_stop:
            entry.initial_stop = entry.stop_price
        protected = exit_policy.pre_tp1_protect_stop(
            entry.entry_price, entry.initial_stop, entry.high_water, entry.tp1, cfg
        )
        if protected is not None and protected > entry.stop_price:
            entry.stop_price = protected
            entry.pre_tp1_armed = True
    if entry.stage >= 1:
        peak = (
            (entry.high_water / entry.entry_price - 1.0) * 100.0
            if entry.entry_price
            else 0.0
        )
        gap = exit_policy.trail_gap_pct(peak, entry.atr_pct, cfg)
        floor_cfg = dict(cfg) if isinstance(cfg, dict) else {}
        floor_cfg["enforce_breakeven"] = True
        floor = exit_policy.effective_trail_floor(
            float(entry.high_water),
            float(entry.entry_price),
            float(entry.atr_pct or 0),
            gap,
            floor_cfg,
        )
        from utils.krx_tick import align_krx_price

        ratchet = align_krx_price(int(floor))
        entry.stop_price = max(entry.stop_price, ratchet)
    hyst = exit_policy.recover_hysteresis_pct(cfg)
    grace = exit_policy.recover_grace_sec(cfg)
    need = exit_policy.confirm_sec(cfg)
    if price <= entry.stop_price:
        entry.tp_breach_at = 0.0
        triggered, entry.breach_at, entry.recover_at, entry.hysteresis_holds = (
            exit_policy.step_breach_timer(
                price=float(price),
                floor_price=float(entry.stop_price),
                now=now,
                breach_at=entry.breach_at,
                recover_at=entry.recover_at,
                confirm_sec=need,
                hysteresis_pct=hyst,
                recover_grace_sec=grace,
                in_open_guard=opening,
                hysteresis_holds=entry.hysteresis_holds,
            )
        )
        if not triggered:
            return None
        return ("trail" if entry.stage >= 1 else "stop"), qty
    _triggered, entry.breach_at, entry.recover_at, entry.hysteresis_holds = (
        exit_policy.step_breach_timer(
            price=float(price),
            floor_price=float(entry.stop_price),
            now=now,
            breach_at=entry.breach_at,
            recover_at=entry.recover_at,
            confirm_sec=need,
            hysteresis_pct=hyst,
            recover_grace_sec=grace,
            in_open_guard=opening,
            hysteresis_holds=entry.hysteresis_holds,
        )
    )
    third = max(1, (entry.base_qty or qty) // 3)
    if entry.stage == 0 and entry.tp1 and price >= entry.tp1:
        if not _tp_ready(entry, now, cfg):
            return None
        return "tp1", (min(third, qty - 1) if qty >= 2 else 0)
    if entry.stage == 1 and entry.tp2 and price >= entry.tp2:
        if not _tp_ready(entry, now, cfg):
            return None
        from utils.settings import get_exit_policy

        cfg_map = cfg if cfg is not None else get_exit_policy()
        mode = str((cfg_map or {}).get("final_take_mode") or "partial_trail").strip().lower()
        if mode == "full":
            return "tp2", qty  # 최종익절선 도달 시 잔량 전량
        return "tp2", (min(third, qty - 1) if qty >= 2 else 0)
    entry.tp_breach_at = 0.0
    return None


_REASONS = {
    "hard": "하한선 이탈 즉시 손절",
    "stop": "손절가 이탈 (60초 확인)",
    "trail": "트레일링·본전 손절가 이탈 (60초 확인)",
    "tp1": "1차 익절 (터치 확인)",
    "tp2": "2차 익절 (터치 확인)",
    "hold_expiry": "전략 보유 기한 만기 청산",
}


def _sell(
    host: str,
    entry: StopEntry,
    qty: int,
    price: int,
    held_qty: int,
    reason: str,
    detail_out: list[str] | None = None,
) -> bool:
    from api.kt10001 import fn_kt10001
    from trading.trade_log import register_order
    from trading.safety_guard import record_trade_result
    from utils.sell_cooldown import record_loss_sell, record_sell
    from utils.trade_strategy import strategy_scope

    full = reason in ("hard", "stop", "trail", "hold_expiry")
    mfe_pct, mae_pct = _mfe_mae_pct(entry)
    meta = (
        f" · MFE {mfe_pct:+.2f}% · MAE {mae_pct:+.2f}%"
        f" · HW {entry.high_water:,} · LW {entry.low_water:,}"
    )
    if entry.pre_tp1_armed:
        meta += " · PreTP1"
    from trading.sell_claim import claim_sell, release_sell

    if not claim_sell(entry.stk_cd):
        msg = "이미 같은 종목 매도 주문이 진행 중입니다."
        if detail_out is not None:
            detail_out.append(msg)
        print(f"[auto_stop] {entry.label} 매도 생략: {msg}", flush=True)
        return False
    from utils.sellable import resolve_order_qty, shortage_message

    # 전량 청산은 미체결 매도에 묶인 수량을 풀고, 익절 일부는 가능 수량만 판다.
    cancel_pending = full
    able, note = resolve_order_qty(host, entry.stk_cd, qty, cancel_pending=cancel_pending)
    if able <= 0:
        release_sell(entry.stk_cd)
        fail_msg = "매도가능수량 부족" + (f" · {note}" if note else "")
        if detail_out is not None:
            detail_out.append(fail_msg)
        print(f"[auto_stop] {entry.label} 매도 생략: {fail_msg}", flush=True)
        return False
    if able < qty:
        print(
            f"[auto_stop] {entry.label} 매도 수량 {qty}주 → 매매가능 {able}주"
            + (f" ({note})" if note else ""),
            flush=True,
        )
        qty = able
    try:
        with strategy_scope(STRATEGY_TAG):
            register_order(
                entry.stk_cd, "sell", strategy=STRATEGY_TAG, qty=qty, stk_nm=entry.stk_nm,
                reason=(
                    f"{_REASONS.get(reason, reason)} · 현재가 {price:,}원 · 손절가 {entry.stop_price:,}원"
                    f"{meta}"
                ),
                scores={
                    "MFE": round(mfe_pct, 4),
                    "MAE": round(mae_pct, 4),
                    "HW": float(entry.high_water or 0),
                    "LW": float(entry.low_water or 0),
                    "PreTP1": 1.0 if entry.pre_tp1_armed else 0.0,
                },
            )
            result = fn_kt10001(host, entry.stk_cd, qty, fill_priority=True)
    except Exception as exc:
        release_sell(entry.stk_cd)
        if detail_out is not None:
            detail_out.append(str(exc))
        _notify(f"[ERR] 자동 청산 {entry.label} 매도 주문 오류: {exc} ({SELL_RETRY_SEC}초 후 재시도)")
        return False
    if result.get("return_code") not in (0, "0", None) and shortage_message(str(result.get("return_msg") or "")):
        able2, note2 = resolve_order_qty(host, entry.stk_cd, qty, cancel_pending=True)
        if able2 > 0:
            try:
                with strategy_scope(STRATEGY_TAG):
                    result = fn_kt10001(host, entry.stk_cd, able2, fill_priority=True)
                qty = able2
                if note2:
                    print(f"[auto_stop] {entry.label} 매도가능 재확인: {note2}", flush=True)
            except Exception as exc:
                release_sell(entry.stk_cd)
                if detail_out is not None:
                    detail_out.append(str(exc))
                _notify(f"[ERR] 자동 청산 {entry.label} 매도 주문 오류: {exc} ({SELL_RETRY_SEC}초 후 재시도)")
                return False
    if result.get("return_code") not in (0, "0", None):
        release_sell(entry.stk_cd)
        fail_msg = str(result.get("return_msg") or "알 수 없는 오류")
        if detail_out is not None:
            detail_out.append(fail_msg)
        _notify(
            f"[ERR] 자동 청산 {entry.label} 매도 실패: {fail_msg} "
            f"({SELL_RETRY_SEC}초 후 재시도)"
        )
        return False
    from utils.trade_costs import net_return_pct

    record_sell(entry.stk_cd)
    is_loss = net_return_pct(entry.entry_price, price) < 0
    if is_loss:
        record_loss_sell(entry.stk_cd)
    record_trade_result(entry.stk_cd, loss=is_loss)
    from trading.fractional_manager import MAX_STEP, manager as fractional

    ord_no = str(result.get("ord_no") or "-")
    try:
        from trading.sell_followup import SellFollowupJob, schedule_sell_followup

        schedule_sell_followup(
            SellFollowupJob(
                host=host,
                stk_cd=entry.stk_cd,
                stk_nm=entry.stk_nm,
                ord_no=ord_no,
                ord_qty=qty,
                strategy=STRATEGY_TAG,
            )
        )
    except Exception as exc:
        print(f"[auto_stop] sell_followup 등록 실패: {exc}", flush=True)
    if full:
        fractional.register_sell(
            entry.stk_cd, entry.stk_nm, ord_no, qty,
            to_step=MAX_STEP, held_before=held_qty, full=True, create=False,
        )
    else:
        fractional.register_sell(
            entry.stk_cd, entry.stk_nm, ord_no, qty,
            to_step=entry.stage + 1, held_before=held_qty, base_qty=entry.base_qty, create=True,
        )
    ret = (price / entry.entry_price - 1) * 100 if entry.entry_price else 0.0
    level = {
        "hard": f"하한선 {entry.hard_floor:,}원",
        "tp1": f"1차 익절가 {entry.tp1:,}원",
        "tp2": f"2차 익절가 {entry.tp2:,}원",
    }.get(reason, f"손절가 {entry.stop_price:,}원")
    left = f" · 잔량 {held_qty - qty:,}주 계속 감시" if not full and held_qty > qty else ""
    protect = " · Pre-TP1 방어 적용" if entry.pre_tp1_armed else ""
    _notify(
        "\n".join([
            "====================",
            f"[1] 자동 청산 ({_REASONS[reason]})",
            "====================",
            f"* 종목: {entry.label}",
            f"* 현재가: {price:,}원 / 기준: {level}",
            f"* 평단 대비: {ret:+.1f}%",
            f"* MFE/MAE: {mfe_pct:+.2f}% / {mae_pct:+.2f}%{protect}",
            f"* 매도 수량: {qty:,}주 (시장가 · 주문번호 {ord_no}){left}",
        ])
    )
    return True


def _advance_stage(entry: StopEntry, price: int, cfg: dict | None = None) -> None:
    """익절 단계 상향: 본전 손절 + 트레일링 시작."""
    entry.stage += 1
    _update_mfe_mae(entry, price)
    entry.stop_price = max(entry.stop_price, exit_policy.breakeven(entry.entry_price, cfg))


# ---------------------------------------------------------------------------
# 전 보유 종목 동기화
# ---------------------------------------------------------------------------


def _sync(host: str, entries: dict[str, StopEntry], holdings: dict[str, Held]) -> bool:
    """등록 안 된 보유 종목을 평단 기준 정책으로 등록. 이미 손절선 아래면 현재가 기준으로 다시 잡고 알림."""
    from utils.stock_blacklist import is_blacklisted

    changed = False
    for code, h in holdings.items():
        if h.qty <= 0 or is_blacklisted(code):
            continue
        entry = entries.get(code)
        if entry is not None:
            # 부분 매도·외부 매도 수량 감소도 동기화 (증가뿐 아니라 감소)
            if entry.status == STATUS_HELD and h.qty > 0 and h.qty != entry.qty:
                entry.qty = h.qty
                changed = True
            continue
        if h.avg <= 0:
            continue
        atr = exit_policy.load_atr_pct(host, code)
        plan = exit_policy.build_plan(h.avg, atr)
        note = ""
        if 0 < h.price <= plan.stop:
            plan_now = exit_policy.build_plan(h.price, atr)
            plan.stop, plan.hard_floor = plan_now.stop, plan_now.hard_floor
            note = (
                f"\n> 이미 평단 기준 손절선 아래({(h.price / h.avg - 1) * 100:+.1f}%)라 즉시 매도하지 않고 "
                "현재가 기준으로 손절을 다시 잡았습니다. auto sell 진단을 권장합니다."
            )
        entry = StopEntry(
            code, h.name or code, h.qty, plan.stop, h.avg, "-",
            datetime.now().isoformat(timespec="seconds"), STATUS_HELD, source="sync",
        )
        _apply_plan(entry, plan)
        entry.base_qty = h.qty
        entries[code] = entry
        changed = True
        _notify(
            "\n".join([
                "====================",
                "[1] 자동 청산 등록 (Auto Stop)",
                "====================",
                f"* 종목: {entry.label}",
                f"* 보유 수량: {h.qty:,}주",
                f"* 평단: {h.avg:,}원",
                f"* 계획: {plan.summary}",
            ]) + note
        )
    return changed


def _check_once() -> None:
    global _last_sync
    from utils.market_hours import is_trading_session
    from utils.settings import get_exit_policy
    from utils import session

    host = session.get_host_url()
    if not host or not session.is_logged_in() or not is_trading_session():
        return
    cfg = get_exit_policy()
    cover_all = bool(cfg.get("cover_all_holdings", True))
    with _lock:
        entries = _load()
        if not entries and not cover_all:
            return
        holdings = _fetch_holdings(host)
        changed = False
        if cover_all and time.monotonic() - _last_sync >= SYNC_SEC:
            _last_sync = time.monotonic()
            changed = _sync(host, entries, holdings)
        today = datetime.now().date().isoformat()
        now = time.time()
        opening = exit_policy.in_open_guard(cfg=cfg)
        for code, entry in list(entries.items()):
            h = holdings.get(code, Held(0, 0))
            if h.price > 0 and entry.last_price != h.price:
                entry.last_price = h.price
                changed = True
            if h.qty <= 0:
                if entry.status == STATUS_HELD:
                    del entries[code]
                    changed = True
                    _notify(f"[자동 청산] {entry.label} 보유 해제 확인 → 감시 종료")
                elif entry.registered_at[:10] < today:
                    del entries[code]
                    changed = True
                    _notify(f"[자동 청산] {entry.label} 접수 후 체결되지 않아 감시 해제")
                continue
            if entry.status == STATUS_PENDING:
                entry.status = STATUS_HELD
                changed = True
                print(f"[auto_stop] {entry.label} 체결 확인 {h.qty}주 · 손절가 {entry.stop_price:,}", flush=True)
            if not entry.tp1:
                atr = exit_policy.load_atr_pct(host, code)
                _apply_plan(entry, exit_policy.build_plan(entry.entry_price, atr, plan_stop=entry.stop_price))
                entry.base_qty = entry.base_qty or entry.qty
                changed = True
            if entry.retry_at > now:
                continue
            before = (
                entry.stop_price,
                entry.high_water,
                entry.low_water,
                entry.pre_tp1_armed,
                entry.breach_at,
                entry.tp_breach_at,
            )
            try:
                from trading.condition_strategy import overlay_exit_cfg

                cfg_use = overlay_exit_cfg(cfg, code)
            except Exception:
                cfg_use = cfg
            action = decide(entry, h.price, h.qty, now, opening, cfg_use)
            if before != (
                entry.stop_price,
                entry.high_water,
                entry.low_water,
                entry.pre_tp1_armed,
                entry.breach_at,
                entry.tp_breach_at,
            ):
                changed = True
            if action is None:
                continue
            reason, qty = action
            changed = True
            if reason in ("tp1", "tp2") and qty <= 0:
                _advance_stage(entry, h.price, cfg)
                _notify(
                    f"{_REASONS[reason]} 도달 {entry.label} — 보유 1주라 매도 없이 손절가를 본전 "
                    f"{entry.stop_price:,}원으로 올리고 트레일링 시작"
                )
                continue
            if not _sell(host, entry, qty, h.price, h.qty, reason):
                entry.retry_at = now + SELL_RETRY_SEC
                continue
            if reason in ("tp1", "tp2"):
                entry.qty -= qty
                _advance_stage(entry, h.price, cfg)
            else:
                del entries[code]
        if changed:
            _save(entries)


def _run() -> None:
    print(f"[auto_stop] 자동 청산 감시 시작 ({POLL_INTERVAL_SEC}초 주기)", flush=True)
    while True:
        try:
            _check_once()
        except Exception as exc:
            print(f"[auto_stop] 감시 중 오류 (계속): {exc}", flush=True)
        time.sleep(POLL_INTERVAL_SEC)


def ensure_running() -> None:
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(target=_run, name="auto_stop", daemon=True)
        _thread.start()


def refresh_final_levels(cfg: dict | None = None) -> int:
    """이미 감시 중인 종목의 하한선·2차(최종) 익절가를 현재 정책(hard_floor_pct·final_take_pct)으로 다시 맞춘다.
    손절가·1차 익절가·진행 단계는 그대로. 하한선은 더 느슨해지는 쪽(낮은 값)만 반영 — 손절가 아래로 다시 잡은 종목은 유지.
    2차 익절은 아직 닿지 않은 종목(stage ≤ 1)만. 반환: 바뀐 종목 수."""
    from utils.settings import get_exit_policy

    cfg = cfg or get_exit_policy()
    changed = 0
    with _lock:
        entries = _load()
        for e in entries.values():
            if e.entry_price <= 0:
                continue
            floor = exit_policy.hard_floor_price(e.entry_price, e.stop_price, cfg)
            floor = min(e.hard_floor, floor) if e.hard_floor else floor
            tp2 = e.tp2
            if e.stage <= 1:
                tp2 = exit_policy.final_take_price(e.entry_price, e.tp1, cfg) or e.tp2
            if (floor, tp2) != (e.hard_floor, e.tp2):
                e.hard_floor, e.tp2 = floor, tp2
                changed += 1
        if changed:
            _save(entries)
    return changed


def resume_auto_stops(*, force: bool = False) -> str | None:
    """평일 장중에만 감시 스레드를 재개하고 안내 문자열을 반환한다.

    장 마감·주말에는 동작하지 않는다. 야간 기동 분은 exit_scheduler 가
    장 개시 직후 한 번 더 호출한다. 같은 날 중복 안내는 생략한다.
    """
    global _resume_day
    from utils.market_hours import is_weekday_session
    from utils.settings import get_exit_policy

    today = datetime.now().date().isoformat()
    if not is_weekday_session():
        print(
            "[auto_stop] 장 마감·휴장 — 자동 청산 감시 재개 생략 (평일 장 개시 시 스케줄러가 시작)",
            flush=True,
        )
        return None
    if not force and _resume_day == today:
        ensure_running()
        return None

    refreshed = refresh_final_levels()
    entries = list_stops()
    cover_all = bool(get_exit_policy().get("cover_all_holdings", True))
    if not entries and not cover_all:
        return None
    ensure_running()
    _resume_day = today
    if not entries:
        return "[OK] 자동 청산 감시 시작 — 장 시간에 보유 종목을 ATR 기준 손절·익절·트레일링으로 자동 등록합니다."
    names = ", ".join(f"{e.stk_nm} {e.stop_price:,}원" for e in entries)
    floor_pct, take_pct = exit_policy.final_levels_pct()
    note = (
        f"\n> 하한선 -{floor_pct:g}% · 최종 익절 +{take_pct:g}% 정책으로 {refreshed}종목 갱신" if refreshed else ""
    )
    return f"[OK] 자동 청산 감시 재개 ({len(entries)}종목, 손절가): {names}{note}"
