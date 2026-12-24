import re
import threading
import time
from contextvars import ContextVar

from api.ka10001 import fn_ka10001
from telegram.confirm_select import parse_selection, pick, selection_hint
from trading.expert_review import SIDE_BUY, ReviewItem, review_orders
from trading.safety_guard import guarded_buy
from utils import session
from utils.krx_tick import price_minus_ticks
from utils.holdings import max_holdings_block_reason
from utils.sell_cooldown import buy_block_reason
from utils.stock_blacklist import trade_block_reason

_BUY_QTY_TICK = re.compile(
    r"^buy\s+(\S+)\s+(\d+)\s+tick\s+(\d+)\s*$",
    re.IGNORECASE,
)
_BUY_MAX_TICK = re.compile(
    r"^buy\s+(\S+)\s+max\s+(\d+)\s+tick\s+(\d+)\s*$",
    re.IGNORECASE,
)
_BUY_QTY_MAX_TICK = re.compile(
    r"^buy\s+(\S+)\s+(\d+)\s+max\s+(\d+)\s+tick\s+(\d+)\s*$",
    re.IGNORECASE,
)


def _parse_price(price_raw: str) -> int | None:
    if not price_raw:
        return None
    try:
        cleaned = str(price_raw).replace(",", "").strip()
        if cleaned.startswith(("+", "-")):
            cleaned = cleaned[1:]
        return int(float(cleaned))
    except ValueError:
        return None


def _fetch_current_price(
    host_url: str, stk_cd: str,
) -> tuple[int, str, int | None, int | None] | str:
    try:
        info = fn_ka10001(host_url, stk_cd)
    except Exception as exc:
        return f"현재가 조회 중 오류가 발생했습니다: {exc}"

    if info.get("return_code") not in (0, "0", None):
        return f"현재가 조회 실패: {info.get('return_msg', '알 수 없는 오류')}"

    cur_prc = _parse_price(info.get("cur_prc", ""))
    if not cur_prc or cur_prc <= 0:
        return "현재가를 확인할 수 없어 주문 가격을 계산하지 못했습니다."

    stk_nm = (info.get("stk_nm") or stk_cd).strip()
    low, high = _limit_price_bounds(info)
    return cur_prc, stk_nm, low, high


def _limit_price_bounds(info: dict) -> tuple[int | None, int | None]:
    low = _parse_price(info.get("lst_pric", ""))
    high = _parse_price(info.get("upl_pric", ""))
    return low, high


def _validate_limit_price(
    limit_uv: int,
    *,
    cur_prc: int,
    low: int | None,
    high: int | None,
) -> str | None:
    if limit_uv <= 0:
        return "계산된 지정가가 0원 이하입니다. 현재가·틱 설정을 확인해 주세요."
    if low and limit_uv < low:
        return (
            f"지정가 {limit_uv:,}원이 하한가({low:,}원)보다 낮습니다. "
            f"틱 수를 줄이거나 직접 가격을 입력해 주세요."
        )
    if high and limit_uv > high:
        return (
            f"지정가 {limit_uv:,}원이 상한가({high:,}원)보다 높습니다."
        )
    if limit_uv > cur_prc:
        return (
            f"지정가 {limit_uv:,}원이 현재가({cur_prc:,}원)보다 높습니다. "
            "매수 지정가는 보통 현재가 이하입니다."
        )
    return None


def _check_cooldown(stk_cd: str) -> str | None:
    return buy_block_reason(stk_cd)


_ACCEPTED = "매수 주문 접수 완료"
_GUARD_CONFIRM_SEC = 120
_guard_bypass: ContextVar[bool] = ContextVar("buy_guard_bypass", default=False)
_pending_lock = threading.Lock()
_pending_buys: list[tuple[float, str]] = []  # (만료 시각, buy 명령)
_current_command: ContextVar[str] = ContextVar("buy_current_command", default="")


def _guard_reply(host_url: str, stk_cd: str, ord_qty: int, ord_uv: int | None, stk_nm: str, cur_prc: int, upper: int) -> str | None:
    """진입 필터. 통과면 None, 자동 경로 차단·수동 경고면 응답 문자열 (수동은 y 승인 대기 등록)."""
    from trading.entry_guard import SOURCE_AUTO, SOURCE_MANUAL, check_entry
    from utils.trade_strategy import current_strategy

    if _guard_bypass.get():
        return None
    if cur_prc <= 0:
        quote = _fetch_current_price(host_url, stk_cd)
        if isinstance(quote, str):
            return None
        cur_prc, stk_nm, _low, upper = quote[0], quote[1], quote[2], quote[3] or 0
    manual = current_strategy() == "telegram"
    price = ord_uv or cur_prc
    result = check_entry(
        host_url, stk_cd, price, ord_qty,
        source=SOURCE_MANUAL if manual else SOURCE_AUTO, name=stk_nm or stk_cd, upper=upper or 0,
    )
    if result.verdict == "pass":
        return None
    head = f"{stk_nm or stk_cd}({stk_cd}) {ord_qty:,}주 @ {price:,}원"
    issues = result.lines(only_issues=True)
    if result.verdict == "block":
        return f"[차단] 진입 필터 차단 — {head}\n" + "\n".join(issues)
    # warn 경로에서도 계획 RR 상세는 lines()에 포함됨
    review = review_orders(
        [ReviewItem(stk_cd, f"{stk_nm or stk_cd}({stk_cd})", SIDE_BUY, f"{ord_qty:,}주 @ {price:,}원 수동 매수", issues)],
        context="진입 필터 경고 항목을 무시하고 매수할지 사용자 확인 대기",
    )
    command = _current_command.get()
    number = 0
    if command:
        with _pending_lock:
            now = time.time()  # 검토가 끝난 뒤 승인 시간을 잰다
            _pending_buys[:] = [p for p in _pending_buys if p[0] > now and p[1] != command]
            _pending_buys.append((now + _GUARD_CONFIRM_SEC, command))
            number = len(_pending_buys)
    lines = [f"[{number}] 진입 필터 경고 — {head}" if number else f"진입 필터 경고 — {head}", *issues]
    lines += review.lines_for(stk_cd, indent="")
    lines.append(review.footer())
    lines.append(
        selection_hint(number, "매수")
        + f" ({_GUARD_CONFIRM_SEC // 60}분 안에 · 애매한 입력은 대기 유지)"
    )
    return "\n".join(lines)


def handle_buy_confirmation(text: str) -> bool:
    """진입 필터 경고 후 입력. y = 대기 중인 경고 매수 전체 · 번호 = 해당 건만 · n = 전체 취소.
    True 면 이 입력은 여기서 끝."""
    from telegram.tel_send import send_message

    with _pending_lock:
        now = time.time()
        live = [cmd for exp, cmd in _pending_buys if exp > now]
        sel = parse_selection(text, len(live))
        # invalid/none 은 대기 유지. all/pick/cancel 만 소진.
        if live and sel.kind in ("all", "pick", "cancel"):
            _pending_buys.clear()
    if not live:
        return False
    if sel.kind == "invalid":
        send_message(f"{sel.error} (경고 매수 대기는 유지됩니다)")
        return True
    if sel.kind in ("all", "pick"):
        chosen, rest = pick(live, sel)
        tail = f" · 나머지 {len(rest)}건 취소" if rest else ""
        send_message(f"진입 필터 경고 무시 — 매수 {len(chosen)}건을 전송합니다.{tail}")
        token = _guard_bypass.set(True)
        try:
            for cmd in chosen:
                send_message(handle_buy(cmd))
        finally:
            _guard_bypass.reset(token)
        return True
    if sel.kind == "cancel":
        send_message(f"진입 필터 경고 매수 {len(live)}건을 취소했습니다.")
        return True
    # 애매한 입력(원문 재전송·음성 오인식 등)은 대기를 유지하고 안내만 한다.
    # 예전에는 즉시 취소+False 라서 '이상한 입력으로 실패'처럼 보였고, 아래로 새 명령이 새어 나갔다.
    send_message(
        "진입 필터 경고 매수 승인 대기 중입니다.\n"
        "실행: y (또는 예·네·번호) · 취소: n\n"
        f"(대기 {len(live)}건 유지)"
    )
    return True


def _portfolio_risk_qty(
    host_url: str, stk_cd: str, ord_qty: int, ord_uv: int | None, stk_nm: str, cur_prc: int
) -> tuple[int, str] | str:
    """포트폴리오 리스크(섹터 Hard/Soft · 시황 주식 비중) → (조정 수량, 안내) 또는 기각 사유 문자열."""
    from trading.market_analyzer import get_market_status
    from trading.portfolio_manager import get_portfolio
    from trading.portfolio_risk import risk_manager

    price = ord_uv or cur_prc
    if price <= 0:
        quote = _fetch_current_price(host_url, stk_cd)
        if isinstance(quote, str):
            return ord_qty, ""  # 시세를 모르면 최종 관문(guarded_buy)의 판정에 맡김
        price = quote[0]
        stk_nm = stk_nm if stk_nm and stk_nm != stk_cd else quote[1]
    try:
        portfolio = get_portfolio(host_url, refresh=True)
        markets = get_market_status(host_url)
    except Exception as exc:
        print(f"[buy] 포트폴리오 리스크 사전 검사 생략: {exc}", flush=True)
        return ord_qty, ""
    amount = ord_qty * price
    if portfolio.total_assets > 0 and amount > portfolio.total_assets:
        return (
            f"매수 거부 — {stk_nm or stk_cd}({stk_cd}) {ord_qty:,}주 × {price:,}원 = {amount:,}원이 "
            f"계좌 총자산 {portfolio.total_assets:,}원을 넘습니다.\n"
            f"금액으로 사려면 max(금액 한도)를 붙이세요: buy {stk_nm or stk_cd} max {ord_qty}"
        )
    decision = risk_manager().evaluate_buy(
        portfolio, stk_cd, ord_qty * price, markets=markets, name=stk_nm or stk_cd
    )
    if decision.rejected:
        return f"매수 기각 — {stk_nm or stk_cd}({stk_cd}) {ord_qty:,}주\n{decision.message}"
    qty = decision.allowed // price
    if qty < ord_qty:
        if qty < 1:
            return f"매수 기각 — {decision.message} → 축소 금액 {decision.allowed:,}원 < 1주 {price:,}원"
        return qty, f"\n{decision.message} → 수량 {ord_qty:,}주 → {qty:,}주"
    return ord_qty, ""


def _place_buy(
    host_url: str,
    stk_cd: str,
    ord_qty: int,
    ord_uv: int | None,
    *,
    stk_nm: str = "",
    cur_prc: int = 0,
    upper: int = 0,
) -> str:
    blocked = (
        trade_block_reason(stk_cd)
        or _check_cooldown(stk_cd)
        or max_holdings_block_reason(stk_cd, host=host_url)
    )
    if blocked:
        return blocked
    sized = _portfolio_risk_qty(host_url, stk_cd, ord_qty, ord_uv, stk_nm, cur_prc)
    if isinstance(sized, str):
        return sized
    ord_qty, risk_note = sized
    guard = _guard_reply(host_url, stk_cd, ord_qty, ord_uv, stk_nm, cur_prc, upper)
    if guard:
        return guard

    from trading.buy_followup import (
        BuyFollowupJob,
        schedule_buy_followup,
        snapshot_before_buy,
    )
    from utils.settings import get_buy_time_settings
    from utils.trade_strategy import current_strategy

    sec, mode = get_buy_time_settings()
    qty_before = 0
    oso_before = frozenset()
    if mode != "off" and sec > 0:
        qty_before, oso_before = snapshot_before_buy(host_url, stk_cd)

    try:
        result = guarded_buy(host_url, stk_cd, ord_qty, ord_uv, source=current_strategy(), name=stk_nm)
    except Exception as exc:
        return f"매수 주문 중 오류가 발생했습니다: {exc}"

    if result.get("return_code") not in (0, "0", None):
        msg = result.get("return_msg", "알 수 없는 오류")
        extra = ""
        if ord_uv is not None and "주문단가" in str(msg):
            extra = f"\n(전송 지정가: {ord_uv:,}원)"
        return f"매수 주문 실패: {msg}{extra}"

    from trading.trade_log import register_order

    reason, scores = _manual_journal(stk_cd, ord_qty, ord_uv)
    register_order(
        stk_cd, "buy", strategy=current_strategy(), qty=ord_qty, stk_nm=stk_nm, reason=reason, scores=scores,
    )
    score_note = f" · 종합 {scores['종합']}점" if scores else ""

    from utils.order_session import route_note

    order_no = str(result.get("ord_no") or "-")
    stop_note = _register_exit(host_url, stk_cd, stk_nm, ord_qty, ord_uv or cur_prc, order_no)
    if mode != "off" and sec > 0 and order_no not in ("", "-"):
        schedule_buy_followup(
            BuyFollowupJob(
                host=host_url,
                stk_cd=stk_cd,
                stk_nm=stk_nm or stk_cd,
                ord_no=order_no,
                ord_qty=ord_qty,
                ord_uv=ord_uv,
                qty_before=qty_before,
                oso_keys_before=oso_before,
                strategy=current_strategy(),
            ),
        )
    return f"{_ACCEPTED}: 주문번호 {order_no}{score_note}{route_note(result)}{stop_note}{risk_note}"


def _manual_journal(stk_cd: str, ord_qty: int, ord_uv: int | None) -> tuple[str, dict]:
    """수동 매수 주문 근거 (사유, 점수 칸). 진입 필터가 방금 매긴 종합 점수가 있으면 함께 남겨
    복기 [전략별 성과 분석] 점수 구간에 수동 매매도 들어가게 한다."""
    from trading.entry_guard import recent_score
    from trading.trade_journal import score_columns

    kind = f"지정가 {ord_uv:,}원" if ord_uv is not None else "시장가"
    item = recent_score(stk_cd)
    scores = score_columns(item.score_breakdown()) if item is not None else {}
    total = f"종합 {item.total}점 · " if item is not None else ""
    return f"수동 매수 · {total}{kind} · {ord_qty:,}주 (텔레그램 buy)", scores


def _register_exit(host_url: str, stk_cd: str, stk_nm: str, qty: int, price: int, order_no: str) -> str:
    """접수 직후 당일 진입 기록 + 자동 청산 등록 (가격을 모르면 시세 조회). 안내 문구 반환."""
    from trading import auto_stop
    from trading.entry_guard import record_entry
    from utils.trade_strategy import current_strategy

    held = False
    try:
        from trading.portfolio_manager import get_portfolio

        pos = get_portfolio(host_url).position(stk_cd)
        held = pos is not None and int(getattr(pos, "qty", 0) or 0) > 0
    except Exception:
        held = False
    record_entry(stk_cd, new_entry=not held)
    if price <= 0:
        quote = _fetch_current_price(host_url, stk_cd)
        if isinstance(quote, str):
            return "\n* 자동 청산: 시세 조회 실패 — 체결 후 잔고 동기화로 등록됩니다."
        price, stk_nm = quote[0], quote[1]
    try:
        entry = auto_stop.register_order_fill(
            host_url, stk_cd, stk_nm if stk_nm and stk_nm != stk_cd else "", qty, price, order_no,
            source=current_strategy(),
        )
    except Exception as exc:
        return f"\n[오류] 자동 청산 등록 실패: {exc}"
    if entry is None:
        return ""
    plan = (
        f"손절 {entry.stop_price:,}원 · 1차 익절 {entry.tp1:,}원 · 2차 익절 {entry.tp2:,}원 · 하한 {entry.hard_floor:,}원"
    )
    return f"\n* 자동 청산 등록 (평단 {entry.entry_price:,}원 기준): {plan}"


def handle_buy_tick(command: str) -> str | None:
    """
    buy … 틱 주문. 틱 패턴이 아니면 None.
    """
    host_url = session.get_host_url()
    if not host_url:
        return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."

    m = _BUY_QTY_MAX_TICK.match(command.strip())
    if m:
        stk_cd, qty_raw, _max_raw, tick_raw = m.groups()
        try:
            ord_qty = int(qty_raw)
            ticks = int(tick_raw)
        except ValueError:
            return "수량과 틱은 정수로 입력해 주세요."
    else:
        m = _BUY_QTY_TICK.match(command.strip())
        if m:
            stk_cd, qty_raw, tick_raw = m.groups()
            try:
                ord_qty = int(qty_raw)
                ticks = int(tick_raw)
            except ValueError:
                return "수량과 틱은 정수로 입력해 주세요."
        else:
            m = _BUY_MAX_TICK.match(command.strip())
            if not m:
                return None
            stk_cd, max_raw, tick_raw = m.groups()
            try:
                max_amount = int(max_raw)
                ticks = int(tick_raw)
            except ValueError:
                return "금액과 틱은 정수로 입력해 주세요."
            if max_amount <= 0:
                return "금액은 1원 이상이어야 합니다."

            price_result = _fetch_current_price(host_url, stk_cd)
            if isinstance(price_result, str):
                return price_result
            cur_prc, stk_nm, low, high = price_result
            ord_qty = max_amount // cur_prc
            if ord_qty < 1:
                return (
                    f"금액({max_amount:,}원)으로 1주도 매수할 수 없습니다. "
                    f"현재가: {cur_prc:,}원"
                )
            limit_uv = price_minus_ticks(cur_prc, ticks)
            bound_err = _validate_limit_price(
                limit_uv, cur_prc=cur_prc, low=low, high=high,
            )
            if bound_err:
                return bound_err
            order_msg = _place_buy(
                host_url, stk_cd, ord_qty, limit_uv, stk_nm=stk_nm, cur_prc=cur_prc, upper=high or 0,
            )
            if not order_msg.startswith(_ACCEPTED):
                return order_msg
            return (
                f"현재가 {cur_prc:,}원 기준 {ticks}틱 낮춘 {limit_uv:,}원에 "
                f"{ord_qty}주 매수 주문을 전송했습니다.\n"
                f"{stk_nm}({stk_cd}) · {order_msg}"
            )

    if ord_qty <= 0:
        return "수량은 1 이상이어야 합니다."
    if ticks < 0:
        return "틱은 0 이상이어야 합니다."

    price_result = _fetch_current_price(host_url, stk_cd)
    if isinstance(price_result, str):
        return price_result
    cur_prc, stk_nm, low, high = price_result

    try:
        limit_uv = price_minus_ticks(cur_prc, ticks)
    except ValueError as exc:
        return str(exc)

    bound_err = _validate_limit_price(
        limit_uv, cur_prc=cur_prc, low=low, high=high,
    )
    if bound_err:
        return bound_err

    order_msg = _place_buy(
        host_url, stk_cd, ord_qty, limit_uv, stk_nm=stk_nm, cur_prc=cur_prc, upper=high or 0,
    )
    if not order_msg.startswith(_ACCEPTED):
        return order_msg

    return (
        f"현재가 {cur_prc:,}원 기준 {ticks}틱 낮춘 {limit_uv:,}원에 "
        f"{ord_qty}주 매수 주문을 전송했습니다.\n"
        f"{stk_nm}({stk_cd}) · {order_msg}"
    )


def _resolve_buy_symbol(command: str) -> tuple[str, str | None]:
    stripped = command.strip()
    if not stripped.lower().startswith("buy "):
        return command, None
    rest = stripped[3:].strip()
    if not rest:
        return command, None
    parts = rest.split()
    symbol = parts[0]
    from utils.stock_lookup import resolve_stk_cd

    code, err = resolve_stk_cd(symbol)
    if err:
        return command, err
    if code == symbol:
        return command, None
    new_rest = " ".join([code, *parts[1:]])
    return f"buy {new_rest}", None


def handle_buy(command: str) -> str:
    """buy {종목코드|종목명} {수량} [지정가] | buy … max … | buy … 틱 지정가 …
    여러 종목은 콤마로 구분 (buy 삼성전자,카카오 10 · buy 삼성전자 10, 카카오 5)."""
    from utils.multi_order import run_orders, split_orders, strip_thousands

    orders = split_orders(command.strip()[3:])
    if orders:
        return run_orders("buy", "매수", orders, handle_buy)
    token = _current_command.set(command.strip())
    try:
        return _handle_single_buy(command)
    finally:
        _current_command.reset(token)


def _handle_single_buy(command: str) -> str:
    from utils.multi_order import strip_thousands

    command = strip_thousands(command)
    command, sym_err = _resolve_buy_symbol(command)
    if sym_err:
        return sym_err

    tick_reply = handle_buy_tick(command)
    if tick_reply is not None:
        return tick_reply

    parts = command.split()
    if len(parts) < 3:
        return (
            "사용법:\n"
            "  buy {종목코드|종목명} {수량} [지정가]\n"
            "  buy {종목코드|종목명} {수량} tick {틱} (tick=틱)\n"
            "  buy {종목코드|종목명} max {금액} tick {틱} (tick=틱)\n"
            "  buy {종목코드|종목명} max {금액} (max=금액 한도, 예: buy 삼성전자 max 100000)\n"
            "  여러 종목: 콤마로 구분 (예: buy 삼성전자,카카오 10 · buy 삼성전자 10, 카카오 5)"
        )

    host_url = session.get_host_url()
    if not host_url:
        return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."

    stk_cd = parts[1]

    if parts[2].lower() == "max":
        if len(parts) != 4:
            return "사용법: buy {종목코드} max {금액} (max=금액 한도, 예: buy 005130 max 100000)"
        try:
            max_amount = int(parts[3])
        except ValueError:
            return "금액은 정수로 입력해 주세요."
        if max_amount <= 0:
            return "금액은 1원 이상이어야 합니다."

        price_result = _fetch_current_price(host_url, stk_cd)
        if isinstance(price_result, str):
            return price_result
        cur_prc, stk_nm, _low, high = price_result

        ord_qty = max_amount // cur_prc
        if ord_qty < 1:
            return (
                f"금액({max_amount:,}원)으로 1주도 매수할 수 없습니다. "
                f"현재가: {cur_prc:,}원"
            )

        order_msg = _place_buy(
            host_url, stk_cd, ord_qty, None, stk_nm=stk_nm, cur_prc=cur_prc, upper=high or 0,
        )
        return (
            f"{stk_nm}({stk_cd}) 시장가 매수 (금액 기준)\n"
            f"한도: {max_amount:,}원 / 현재가: {cur_prc:,}원 / 수량: {ord_qty}주\n"
            f"{order_msg}"
        )

    try:
        ord_qty = int(parts[2])
    except ValueError:
        return (
            "수량은 정수로 입력해 주세요.\n"
            "금액 기준 매수: buy {종목코드} max {금액} (max=금액 한도, 예: buy 005130 max 100000)"
        )

    ord_uv = None
    if len(parts) >= 4:
        try:
            ord_uv = int(parts[3])
        except ValueError:
            return "지정가는 정수로 입력해 주세요."

    return _place_buy(host_url, stk_cd, ord_qty, ord_uv)
