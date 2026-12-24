"""매매 서킷브레이커(Failsafe) — 종목 총점과 무관하게 모든 매수 주문 직전에 거치는 마지막 관문.

총점이 매수 기준을 넘어도 아래 조건 중 하나라도 걸리면 주문을 보내지 않는다 (경고·y 승인 없이 즉시 차단).
기준값은 settings safety_guard.
  1) 당일 손실 한도  kt00004 당일투자손익(tdy_lspft) ≤ −(총자산 × daily_loss_pct%) → 당일 매수 전면 중단
  2) 연속 손절       최근 매도 결과가 loss_streak 회 연속 손실 → 마지막 손실 후 loss_streak_pause_min 분 중단
                    (중단 시간이 지나면 연속 횟수를 0부터 다시 세고, warmup_trades회·warmup_scale 비중 워밍업)
  3) 지수 급락       소속 시장 당일 등락 ≤ index_drop_pct(기본 -3%), 또는 코스피·코스닥 중 하나라도 ≤ index_drop_any_pct(기본 -4%)
  4) 종목 이상       거래정지·정리매매 / 당일 등락 ≥ stock_surge_pct / 현재가 ≥ 상한가 × upper_limit_pct%
                    / VI 발동 중이거나 해제 후 vi_cooldown_min 분 이내 (ka10054)
  5) 일일 매수 한도  누적 주문 금액 총자산 × max_daily_buy_pct% (횟수 한도는 쓰지 않음)
  6) 포트폴리오 리스크 (trading/portfolio_risk) — 섹터 Hard 한도 초과·시황 연동 주식 비중 여력 부족이면 차단
                    (Soft 축소는 auto buy 배정·수동 buy 수량 단계에서 먼저 적용)

조회 실패 정책 (fail-closed): 판정에 꼭 필요한 데이터(잔고·시황·종목 시세)를 못 받으면 차단한다.
  예외 — 상한가 필드 누락·VI(ka10054) 조회 실패는 평시 통과. 단 당일 등락 ≥ vi_fail_closed_surge_pct 이면
        VI 조회 실패도 hard 차단. 당일 VI ≥ vi_max_daily_count 회면 쿨다운 후에도 신규 매수 차단.
연동: guarded_buy() 한 곳으로 감싸 auto buy·watch buy·패닉 추매·텔레그램 buy·미체결 재주문이 모두 통과한다.
     연속 손절은 매도 경로(auto_stop·auto_sell·stls·trst)가 record_trade_result() 로 결과를 남긴다.
로그: logs/safety_guard.log (차단 WARNING · 통과 INFO, 1MB × 5개 순환) + 콘솔.
     계좌·시장 단위 차단(1~3·5)은 텔레그램으로 사유별 하루 1회 알림.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from utils.formatters import to_float
from utils.settings import get_safety_guard

_ROOT = Path(__file__).resolve().parent.parent
_STATE_FILE = _ROOT / "config" / "data" / "safety_guard_state.json"
_LOG_FILE = _ROOT / "logs" / "safety_guard.log"
BLOCK_CODE = "SAFETY_GUARD"
MAX_RESULTS = 50
SCOPE_ACCOUNT = "account"
SCOPE_MARKET = "market"
SCOPE_STOCK = "stock"
_SEP = "===================="
_lock = threading.Lock()


# ---------------------------------------------------------------------------
# 로깅
# ---------------------------------------------------------------------------


def _build_logger() -> logging.Logger:
    logger = logging.getLogger("ai_stock.safety_guard")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(_LOG_FILE, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    except OSError as exc:
        print(f"[safety_guard] 로그 파일 열기 실패 (콘솔만 기록): {exc}", flush=True)
    return logger


_log = _build_logger()


def _emit(level: int, message: str) -> None:
    _log.log(level, message)
    print(f"[safety_guard] {logging.getLevelName(level)} {message}", flush=True)


# ---------------------------------------------------------------------------
# 판정 결과
# ---------------------------------------------------------------------------


@dataclass
class SafetyCheck:
    key: str
    label: str
    ok: bool | None  # None = 판정 불가
    detail: str
    hard: bool = True  # 판정 불가일 때 차단(fail-closed) 여부
    scope: str = SCOPE_STOCK

    @property
    def blocking(self) -> bool:
        return self.ok is False or (self.ok is None and self.hard)

    @property
    def line(self) -> str:
        tag = "[OK]" if self.ok else "[BLOCK]" if self.blocking else "[N/A]"
        return f"{tag} {self.label}: {self.detail}"


@dataclass
class SafetyVerdict:
    code: str
    name: str
    qty: int
    price: int
    source: str
    checks: list[SafetyCheck] = field(default_factory=list)
    disabled: bool = False

    @property
    def blockers(self) -> list[SafetyCheck]:
        return [c for c in self.checks if c.blocking]

    @property
    def blocked(self) -> bool:
        return not self.disabled and bool(self.blockers)

    @property
    def amount(self) -> int:
        return max(self.qty, 0) * max(self.price, 0)

    @property
    def reason(self) -> str:
        return " / ".join(f"{c.label}: {c.detail}" for c in self.blockers)


# ---------------------------------------------------------------------------
# 개별 판정 (순수 함수 — 데이터만 받아 SafetyCheck)
# ---------------------------------------------------------------------------


def check_daily_loss(day_pnl: float | None, total_assets: int, cfg: dict) -> SafetyCheck:
    label = "당일 손실 한도"
    limit_pct = float(cfg["daily_loss_pct"])
    if limit_pct <= 0:
        return SafetyCheck("daily_loss", label, True, "비활성", scope=SCOPE_ACCOUNT)
    if day_pnl is None or total_assets <= 0:
        return SafetyCheck("daily_loss", label, None, "당일 손익·총자산 조회 불가", scope=SCOPE_ACCOUNT)
    limit = total_assets * limit_pct / 100
    rate = day_pnl / total_assets * 100
    detail = f"당일 손익 {day_pnl:+,.0f}원 ({rate:+.2f}%) / 한도 -{limit_pct:g}% (-{limit:,.0f}원)"
    return SafetyCheck("daily_loss", label, day_pnl > -limit, detail, scope=SCOPE_ACCOUNT)


def loss_streak(results: list[dict], since: str = "") -> tuple[int, str]:
    """since(ISO) 이후 매도 결과 중 끝에서부터 이어진 손실 횟수와 마지막 손실 시각."""
    streak, last = 0, ""
    for row in reversed(results):
        at = str(row.get("at", ""))
        if (since and at <= since) or not row.get("loss"):
            break
        streak += 1
        last = last or at
    return streak, last


def check_loss_streak(results: list[dict], since: str, now: datetime, cfg: dict) -> tuple[SafetyCheck, bool]:
    """(판정, 중단 시간 경과로 연속 횟수를 초기화해야 하는지)."""
    label = "연속 손절"
    limit = int(cfg["loss_streak"])
    pause = float(cfg["loss_streak_pause_min"])
    if limit <= 0:
        return SafetyCheck("loss_streak", label, True, "비활성", scope=SCOPE_ACCOUNT), False
    streak, last = loss_streak(results, since)
    if streak < limit:
        return SafetyCheck("loss_streak", label, True, f"연속 손실 {streak}/{limit}회", scope=SCOPE_ACCOUNT), False
    try:
        last_dt = datetime.fromisoformat(last)
        if last_dt.tzinfo is not None and now.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=None)
        elif last_dt.tzinfo is None and now.tzinfo is not None:
            last_dt = last_dt.replace(tzinfo=now.tzinfo)
        until = last_dt + timedelta(minutes=pause)
    except (ValueError, TypeError) as exc:
        _emit(logging.WARNING, f"연속 손절 시각 손상 — 해당 기록 무시 ({last!r}: {exc})")
        return SafetyCheck("loss_streak", label, True, "연속 손절 시각 손상 — 해당 기록 무시", scope=SCOPE_ACCOUNT), False
    if now < until:
        detail = f"연속 손실 {streak}회 ≥ {limit}회 → {until:%m/%d %H:%M}까지 매수 중단 ({pause:g}분)"
        return SafetyCheck("loss_streak", label, False, detail, scope=SCOPE_ACCOUNT), False
    detail = f"연속 손실 {streak}회 · 중단 시간 경과({until:%H:%M}) → 횟수 초기화 후 재개"
    return SafetyCheck("loss_streak", label, True, detail, scope=SCOPE_ACCOUNT), True


def check_index_crash(markets: dict[str, Any], market_code: str, cfg: dict) -> SafetyCheck:
    """markets: {시장코드: MarketStatus(change_pct, kr_name)}. 소속 시장 미확인이면 모든 시장에 소속 기준 적용."""
    label = "지수 급락"
    if not markets:
        return SafetyCheck("index_crash", label, None, "시황(지수) 조회 불가", scope=SCOPE_MARKET)
    own_limit, any_limit = float(cfg["index_drop_pct"]), float(cfg["index_drop_any_pct"])
    seen, bad = [], []
    for code, st in markets.items():
        limit = own_limit if (not market_code or code == market_code) else any_limit
        seen.append(f"{st.kr_name} {st.change_pct:+.2f}%")
        if st.change_pct <= limit:
            bad.append(f"{st.kr_name} {st.change_pct:+.2f}% ≤ {limit:g}%")
    if bad:
        return SafetyCheck("index_crash", label, False, " · ".join(bad), scope=SCOPE_MARKET)
    detail = f"{' · '.join(seen)} (소속 시장 {own_limit:g}% · 전체 {any_limit:g}% 기준)"
    return SafetyCheck("index_crash", label, True, detail, scope=SCOPE_MARKET)


def check_suspended(meta: dict, price: int | None) -> SafetyCheck:
    label = "거래정지"
    audit, warning = str(meta.get("audit", "")), str(meta.get("warning", ""))
    if audit == "거래정지":
        return SafetyCheck("suspended", label, False, "감리구분 거래정지")
    if warning == "2":
        return SafetyCheck("suspended", label, False, "정리매매 종목")
    if price is None:
        return SafetyCheck("suspended", label, None, "현재가 조회 불가 (거래 가능 여부 확인 불가)")
    if price <= 0:
        return SafetyCheck("suspended", label, False, "현재가 0원 (거래정지 추정)")
    return SafetyCheck("suspended", label, True, "정상 거래")


def check_surge(change_pct: float | None, cfg: dict) -> SafetyCheck:
    label = "당일 급등"
    limit = float(cfg["stock_surge_pct"])
    if change_pct is None:
        return SafetyCheck("surge", label, None, "등락률 조회 불가")
    return SafetyCheck("surge", label, change_pct < limit, f"당일 {change_pct:+.2f}% (기준 +{limit:g}% 미만)")


def check_upper_limit(price: int | None, upper: int | None, cfg: dict) -> SafetyCheck:
    label = "상한가 근접"
    pct = float(cfg["upper_limit_pct"])
    if not price or not upper or upper <= 0:
        return SafetyCheck("upper_limit", label, None, "상한가 미확인", hard=False)
    line = upper * pct / 100
    return SafetyCheck(
        "upper_limit", label, price < line, f"현재가 {price:,} / 상한가 {upper:,} (×{pct:g}% = {line:,.0f} 미만)"
    )


def _today_at(hhmmss: str, now: datetime) -> datetime | None:
    text = str(hhmmss or "").strip()
    if len(text) < 6 or not text[:6].isdigit():
        return None
    return now.replace(hour=int(text[0:2]), minute=int(text[2:4]), second=int(text[4:6]), microsecond=0)


def check_vi(
    events: list[dict] | None,
    now: datetime,
    cfg: dict,
    *,
    change_pct: float | None = None,
) -> SafetyCheck:
    """VI 쿨다운·당일 반복 발동 상한·ka10054 실패 시 급등 Fail-closed."""
    label = "VI 발동"
    try:
        fail_closed_pct = float(cfg.get("vi_fail_closed_surge_pct", 10.0))
    except (TypeError, ValueError):
        fail_closed_pct = 10.0
    try:
        max_daily = max(0, int(cfg.get("vi_max_daily_count", 2)))
    except (TypeError, ValueError):
        max_daily = 2

    if events is None:
        if change_pct is not None and change_pct >= fail_closed_pct:
            return SafetyCheck(
                "vi",
                label,
                False,
                f"ka10054 조회 실패 + 급등({change_pct:+.1f}% >= {fail_closed_pct:g}%) 안전 차단",
                hard=True,
            )
        return SafetyCheck("vi", label, None, "ka10054 조회 실패 — VI 확인 불가", hard=False)

    valid_starts: list[datetime] = []
    for row in events:
        start = _today_at(row.get("trde_cntr_proc_time", ""), now)
        if start is None or start > now:
            continue
        valid_starts.append(start)
    vi_count = len(valid_starts)
    if max_daily > 0 and vi_count >= max_daily:
        return SafetyCheck(
            "vi",
            label,
            False,
            f"당일 VI {vi_count}회 누적 (상한 {max_daily}회 도달)",
        )

    try:
        cooldown_min = float(cfg.get("vi_cooldown_min", 10))
    except (TypeError, ValueError):
        cooldown_min = 10.0
    cooldown = timedelta(minutes=cooldown_min)
    for row in events:
        start = _today_at(row.get("trde_cntr_proc_time", ""), now)
        release = _today_at(row.get("virelis_time", ""), now)
        if start is None or start > now:
            continue
        if release is None or now < release + cooldown:
            kind = str(row.get("viaplc_tp") or "VI")
            span = f"{start:%H:%M:%S}~{release:%H:%M:%S}" if release else f"{start:%H:%M:%S}~해제 전"
            detail = f"{kind} VI {span} · 해제 후 {int(cooldown.total_seconds()) // 60}분 이내"
            return SafetyCheck("vi", label, False, detail)
    detail = f"당일 VI {vi_count}회 · 현재 미발동" if vi_count else "당일 VI 발동 없음"
    return SafetyCheck("vi", label, True, detail)


def check_portfolio_risk(portfolio: Any, code: str, amount: int, markets: dict, name: str = "") -> SafetyCheck:
    """포트폴리오 리스크 최종 관문 — 섹터 Hard 한도·시황 주식 비중 여력만 (Soft 축소는 배정 단계에서 이미 적용)."""
    from trading.portfolio_risk import risk_manager

    label = "포트폴리오 리스크"
    if portfolio is None:
        return SafetyCheck("portfolio_risk", label, None, "잔고 조회 불가", scope=SCOPE_ACCOUNT)
    try:
        d = risk_manager().evaluate_buy(portfolio, code, amount, markets=markets, name=name, soft=False)
    except Exception as exc:
        return SafetyCheck("portfolio_risk", label, None, f"판정 오류: {exc}", scope=SCOPE_ACCOUNT)
    if d.rejected:
        return SafetyCheck("portfolio_risk", label, False, d.message, scope=SCOPE_ACCOUNT)
    if d.allowed < amount:
        return SafetyCheck(
            "portfolio_risk", label, False, f"주문 {amount:,}원 > 허용 {d.allowed:,}원 — {d.message}", scope=SCOPE_ACCOUNT
        )
    detail = d.limit.label if d.limit else "섹터·주식 비중 한도 이내"
    return SafetyCheck("portfolio_risk", label, True, f"{d.sector or '업종 미확인'} · {detail}", scope=SCOPE_ACCOUNT)


def check_order_limit(state: dict, amount: int, total_assets: int, cfg: dict) -> SafetyCheck:
    label = "일일 매수 한도"
    pct = float(cfg["max_daily_buy_pct"])
    count, spent = int(state.get("buys", 0)), int(state.get("buy_amount", 0))
    problems: list[str] = []
    cap_text = "금액 한도 없음"
    if pct > 0:
        if total_assets <= 0:
            return SafetyCheck("order_limit", label, None, "총자산 조회 불가 (금액 한도 판정 불가)", scope=SCOPE_ACCOUNT)
        cap = total_assets * pct / 100
        cap_text = f"누적 {spent:,}원 + 이번 {amount:,}원 / 한도 {cap:,.0f}원 (총자산 {pct:g}%)"
        if spent + amount > cap:
            problems.append(f"금액 한도 초과 — {cap_text}")
    if problems:
        return SafetyCheck("order_limit", label, False, " · ".join(problems), scope=SCOPE_ACCOUNT)
    return SafetyCheck(
        "order_limit", label, True, f"당일 매수 {count}회 (횟수 한도 없음) · {cap_text}", scope=SCOPE_ACCOUNT
    )


# ---------------------------------------------------------------------------
# 상태 (당일 매수 집계 · 매도 결과 · 알림 기록)
# ---------------------------------------------------------------------------


def _load_state(now: datetime) -> dict:
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    day = now.strftime("%Y%m%d")
    if data.get("day") != day:
        data.update(day=day, buys=0, buy_amount=0, alerts=[])
    data.setdefault("results", [])
    data.setdefault("streak_reset_at", "")
    data.setdefault("warmup_remaining", 0)
    data.setdefault("warmup_reason", "")
    return data


def _save_state(data: dict) -> None:
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=_STATE_FILE.parent,
            prefix=".safety_state_",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, _STATE_FILE)
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def start_warmup(*, reason: str = "", now: datetime | None = None, cfg: dict | None = None) -> int:
    """쿨다운 해제 직후 워밍업 잔여 횟수 초기화. returns remaining."""
    cfg = cfg or get_safety_guard()
    trades = max(0, int(cfg.get("warmup_trades", 2)))
    now = now or datetime.now()
    why = (reason or "연속 손절 쿨다운 해제")[:120]
    with _lock:
        state = _load_state(now)
        state["warmup_remaining"] = trades
        state["warmup_reason"] = why
        _save_state(state)
    if trades > 0:
        scale = float(cfg.get("warmup_scale", 0.5))
        _emit(logging.INFO, f"워밍업 시작 remaining={trades} scale={scale:g} reason={why}")
    return trades


def clear_warmup(*, now: datetime | None = None, why: str = "") -> None:
    now = now or datetime.now()
    with _lock:
        state = _load_state(now)
        if not _clear_warmup_locked(state):
            return
        _save_state(state)
    _emit(logging.INFO, f"워밍업 종료{(' — ' + why) if why else ''}")


def _note_warmup_buy_locked(state: dict) -> tuple[int, bool]:
    rem = int(state.get("warmup_remaining") or 0)
    if rem <= 0:
        return 0, False
    rem -= 1
    state["warmup_remaining"] = rem
    if rem <= 0:
        state["warmup_reason"] = ""
    return rem, True


def _clear_warmup_locked(state: dict) -> bool:
    if int(state.get("warmup_remaining") or 0) <= 0 and not state.get("warmup_reason"):
        return False
    state["warmup_remaining"] = 0
    state["warmup_reason"] = ""
    return True


def note_warmup_buy(*, now: datetime | None = None) -> int:
    """워밍업 중 매수 1회 소비. returns 남은 횟수."""
    now = now or datetime.now()
    with _lock:
        state = _load_state(now)
        rem, consumed = _note_warmup_buy_locked(state)
        if consumed:
            _save_state(state)
    if consumed:
        _emit(logging.INFO, f"워밍업 매수 소비 → remaining={rem}")
    return rem


def get_warmup_scale(*, now: datetime | None = None) -> float:
    """워밍업 중이면 warmup_scale(기본 0.5), 아니면 1.0."""
    cfg = get_safety_guard()
    now = now or datetime.now()
    with _lock:
        state = _load_state(now)
        rem = int(state.get("warmup_remaining") or 0)
    if rem <= 0:
        return 1.0
    try:
        return max(0.1, min(1.0, float(cfg.get("warmup_scale", 0.5))))
    except (TypeError, ValueError):
        return 0.5


def warmup_status(*, now: datetime | None = None) -> dict:
    """텔레그램/리포트용 {active, remaining, scale, reason}."""
    cfg = get_safety_guard()
    now = now or datetime.now()
    with _lock:
        state = _load_state(now)
        rem = int(state.get("warmup_remaining") or 0)
        reason = str(state.get("warmup_reason") or "")
    scale = get_warmup_scale(now=now) if rem > 0 else 1.0
    return {
        "active": rem > 0,
        "remaining": rem,
        "scale": scale,
        "reason": reason,
        "warmup_trades": int(cfg.get("warmup_trades", 2)),
    }


def format_warmup_status(*, now: datetime | None = None) -> str:
    st = warmup_status(now=now)
    lines = [
        _SEP,
        "[1] 연패 워밍업 가드 상태",
        _SEP,
    ]
    if st["active"]:
        lines.append(
            f"* 워밍업 모드: 활성 (잔여 {st['remaining']}회 / 진입 비중 {st['scale'] * 100:.0f}%)"
        )
    else:
        lines.append("* 워밍업 모드: 비활성 (정상 비중 1.0)")
    if st["reason"]:
        lines.append(f"- 직전 쿨다운 사유: {st['reason']}")
    else:
        lines.append("- 직전 쿨다운 사유: 없음")
    lines.append("> 요약: 쿨다운 해제 직후 축소 비중 진입으로 연속 손실 확대 방지")
    lines.append(_SEP)
    return "\n".join(lines)


def record_buy_order(code: str, amount: int, *, now: datetime | None = None) -> None:
    """매수 주문 접수 성공 후 당일 횟수·금액 누적 (guarded_buy 가 호출)."""
    now = now or datetime.now()
    with _lock:
        state = _load_state(now)
        state["buys"] = int(state["buys"]) + 1
        state["buy_amount"] = int(state["buy_amount"]) + max(int(amount), 0)
        rem, consumed = _note_warmup_buy_locked(state)
        _save_state(state)
    _emit(logging.INFO, f"매수 접수 집계 code={code} amount={amount:,} → 당일 {state['buys']}회 · {state['buy_amount']:,}원")
    if consumed:
        _emit(logging.INFO, f"워밍업 매수 소비 → remaining={rem}")


def record_trade_result(code: str, *, loss: bool, now: datetime | None = None) -> None:
    """매도 주문 접수 시 손익 결과 기록 (연속 손절 판정용). 기록 실패는 매도 흐름을 막지 않는다."""
    now = now or datetime.now()
    try:
        cleared = False
        with _lock:
            state = _load_state(now)
            state["results"] = (state["results"] + [
                {"code": code, "loss": bool(loss), "at": now.isoformat(timespec="seconds")}
            ])[-MAX_RESULTS:]
            if not loss:
                cleared = _clear_warmup_locked(state)
            _save_state(state)
            streak, _ = loss_streak(state["results"], state["streak_reset_at"])
        if cleared:
            _emit(logging.INFO, f"워밍업 종료 — 익절 확정({code})")
        limit = int(get_safety_guard().get("loss_streak", 0))
        level = logging.WARNING if loss and limit > 0 and streak >= limit else logging.INFO
        _emit(level, f"매도 결과 code={code} {'손실' if loss else '이익'} → 연속 손실 {streak}회 (한도 {limit}회)")
    except Exception as exc:
        _emit(logging.ERROR, f"매도 결과 기록 실패 code={code}: {exc}")


# ---------------------------------------------------------------------------
# 종합
# ---------------------------------------------------------------------------


def _safe(fn: Callable[[], Any], what: str) -> Any:
    try:
        return fn()
    except Exception as exc:
        _emit(logging.WARNING, f"{what} 조회 실패: {exc}")
        return None


def _parse_quote(body: dict | None) -> dict | None:
    """ka10001 → {'price', 'change_pct', 'upper'} (부호 제거한 가격). 응답 오류면 None."""
    if not body or str(body.get("return_code")) not in ("0", "0.0", "None"):
        return None
    price, change, upper = (to_float(body.get(k), None) for k in ("cur_prc", "flu_rt", "upl_pric"))
    if price is None:
        return None
    return {
        "price": int(abs(price)),
        "change_pct": change,
        "upper": int(abs(upper)) if upper else None,
    }


def _run_checks(host: str, verdict: SafetyVerdict, cfg: dict, now: datetime, count_order: bool) -> None:
    from api.ka10001 import fn_ka10001
    from api.ka10054 import fetch_vi_events
    from trading.market_analyzer import get_market_status
    from trading.portfolio_manager import get_portfolio
    from utils.stock_lookup import lookup_stock_meta

    code = verdict.code
    portfolio = _safe(lambda: get_portfolio(host, refresh=True), "잔고(kt00004)")
    total_assets = portfolio.total_assets if portfolio else 0
    meta = _safe(lambda: lookup_stock_meta(code, host=host), "종목 메타") or {}
    quote = _parse_quote(_safe(lambda: fn_ka10001(host, code), "기본정보(ka10001)"))
    if quote and not verdict.price:
        verdict.price = quote["price"]  # 시장가 주문은 현재가로 금액 한도 판정
    markets = _safe(lambda: get_market_status(host), "시황(지수)") or {}
    vi_events = _safe(lambda: fetch_vi_events(host, code), "VI(ka10054)")

    with _lock:
        state = _load_state(now)
    streak_check, resume = check_loss_streak(state["results"], state["streak_reset_at"], now, cfg)

    verdict.checks += [
        check_daily_loss(portfolio.day_pnl if portfolio else None, total_assets, cfg),
        streak_check,
        check_index_crash(markets, str(meta.get("market", "")), cfg),
        check_suspended(meta, quote["price"] if quote else None),
        check_surge(quote["change_pct"] if quote else None, cfg),
        check_upper_limit(quote["price"] if quote else None, quote["upper"] if quote else None, cfg),
        check_vi(
            vi_events,
            now,
            cfg,
            change_pct=quote["change_pct"] if quote else None,
        ),
    ]
    verdict.checks.append(check_portfolio_risk(portfolio, code, verdict.amount, markets, verdict.name))
    if count_order:
        verdict.checks.append(check_order_limit(state, verdict.amount, total_assets, cfg))
    if resume and not any(c.blocking for c in verdict.checks):
        with _lock:
            state = _load_state(now)
            state["streak_reset_at"] = now.isoformat(timespec="seconds")
            _save_state(state)
        _emit(logging.INFO, f"연속 손절 중단 시간 경과 → 연속 횟수 초기화 ({streak_check.detail})")
        start_warmup(reason=f"연속 손절 쿨다운 해제 — {streak_check.detail}", now=now, cfg=cfg)


def _log_verdict(v: SafetyVerdict) -> None:
    head = (
        f"code={v.code} name={v.name} source={v.source} qty={v.qty:,} "
        f"price={v.price:,} amount={v.amount:,}"
    )
    if v.blocked:
        _emit(logging.WARNING, f"BLOCK {head} | {v.reason}")
        for c in v.checks:
            _log.warning("  %s", c.line)
        return
    soft = [c for c in v.checks if c.ok is None]
    tail = f" | 판정 불가(통과): {'; '.join(c.label + ' ' + c.detail for c in soft)}" if soft else ""
    _emit(logging.INFO, f"PASS {head}{tail}")
    for c in v.checks:
        _log.info("  %s", c.line)


def _alert_account_block(v: SafetyVerdict, now: datetime) -> None:
    """계좌·시장 단위 차단은 사유별 하루 1회 텔레그램 알림 (종목 단위는 주문 응답으로만 안내)."""
    hits = [c for c in v.blockers if c.scope in (SCOPE_ACCOUNT, SCOPE_MARKET)]
    if not hits:
        return
    with _lock:
        state = _load_state(now)
        fresh = [c for c in hits if c.key not in state["alerts"]]
        if not fresh:
            return
        state["alerts"] = state["alerts"] + [c.key for c in fresh]
        _save_state(state)
    text = "\n".join(
        [
            _SEP,
            "[1] 매매 안전장치 발동 (Circuit Breaker)",
            _SEP,
            *[f"* {c.label}: {c.detail}" for c in fresh],
            f"* 차단 주문: {v.name} ({v.code}) {v.qty:,}주 · {v.source}",
            "> 조건이 풀릴 때까지 모든 신규 매수 주문을 차단합니다. (상세: logs/safety_guard.log)",
        ]
    )
    try:
        from telegram.tel_send import send_message

        send_message(text)
    except Exception as exc:
        _emit(logging.ERROR, f"텔레그램 알림 실패: {exc}")


def check_safety_guard(
    host: str,
    code: str,
    qty: int,
    price: int | None = None,
    *,
    source: str,
    name: str = "",
    count_order: bool = True,
    now: datetime | None = None,
) -> SafetyVerdict:
    """주문 직전 안전장치. 예외를 밖으로 던지지 않는다 (내부 오류도 차단으로 처리).
    count_order=False: 이미 접수됐던 주문의 재주문(미체결 재전송) — 일일 한도 집계·판정 제외."""
    now = now or datetime.now()
    verdict = SafetyVerdict(code, name or code, int(qty), int(price or 0), source)
    cfg = get_safety_guard()
    if not cfg.get("enabled", True):
        verdict.disabled = True
        _emit(logging.WARNING, f"비활성(enabled=false) — 검사 생략 code={code} source={source}")
        return verdict
    try:
        _run_checks(host, verdict, cfg, now, count_order)
    except Exception as exc:
        verdict.checks.append(
            SafetyCheck("internal", "안전장치 내부 오류", None, f"{type(exc).__name__}: {exc}", scope=SCOPE_ACCOUNT)
        )
    _log_verdict(verdict)
    if verdict.blocked:
        _alert_account_block(verdict, now)
    return verdict


def blocked_order_result(verdict: SafetyVerdict) -> dict:
    """주문 API 실패 응답과 같은 모양 — 호출 측 기존 실패 처리(return_code≠0)를 그대로 탄다."""
    return {"return_code": BLOCK_CODE, "return_msg": f"[안전장치 차단] {verdict.reason}"}


def guarded_buy(
    host: str,
    code: str,
    qty: int,
    price: int | None = None,
    *,
    source: str,
    name: str = "",
    count_order: bool = True,
) -> dict:
    """check_safety_guard 통과 시에만 매수 주문(kt10000). 차단되면 API 를 부르지 않고 실패 응답 dict."""
    from api.kt10000 import fn_kt10000

    verdict = check_safety_guard(host, code, qty, price, source=source, name=name, count_order=count_order)
    if verdict.blocked:
        return blocked_order_result(verdict)
    result = fn_kt10000(host, code, qty, price)
    rc = result.get("return_code") if isinstance(result, dict) else None
    is_ok = rc in (0, "0")
    if count_order and is_ok:
        record_buy_order(code, verdict.amount)
    elif count_order and not is_ok:
        _emit(logging.WARNING, f"주문 응답 return_code 비정상({rc!r}) — 일일 매수 집계 제외({code})")
    return result
