"""kis — 한국투자증권 OpenAPI (키움 명령 미러: kis_bridge)."""

from __future__ import annotations

from kis.kis_auth import LoginResult
from kis.kis_session import (
    KisSessionError,
    account_label,
    get_credentials,
    get_approval_key,
    get_expires_at,
    get_mode,
    is_logged_in,
    token_from_cache,
)
from utils.settings import get_kis

USAGE = (
    "한국투자증권(KIS) — 접두사 kis + 키움과 동일한 명령 (별도 세션)\n"
    "  kis login paper | kis login real | kis logout | kis status\n"
    "  kis r | kis srch {종목} | kis buy/sell | kis anal | kis live | kis flow\n"
    "  kis watch · kis watch real {한투|삼증} | kis auto buy/sell\n"
    "  kis recmchart/recmtotal\n"
    "  kis cond (실전+hts_id)\n"
    "  kis help | kis blacklist … (설정·공통 명령)\n"
    "  자세히: kis help"
)

_MODE_LABEL = {"paper": "모의투자", "real": "실전투자"}


def _host_short(host: str) -> str:
    if "openapivts" in host:
        return "openapivts.koreainvestment.com"
    if "openapi.koreainvestment" in host:
        return "openapi.koreainvestment.com"
    return host.replace("https://", "").split(":")[0]


def _rps_line(mode: str) -> str:
    cfg = get_kis()
    rps = cfg.get("real_rps", 15.0) if mode == "real" else cfg.get("paper_rps", 1.8)
    label = "실전" if mode == "real" else "모의투자"
    return f"초당 {rps:g}건 ({label} 안전 모드)"


def format_login_report(result: LoginResult) -> str:
    from trading.report_format import SEP, section_title

    mode_label = _MODE_LABEL.get(result.mode, result.mode)
    token_line = (
        "캐시 복원 (재발급 없음)" if not result.token_new else f"신규 발급 완료 (만료: {result.expires_at:%Y-%m-%d %H:%M:%S})"
    )
    s = result.balance_summary
    lines = [
        *section_title(1, f"한국투자증권 로그인 결과 ({mode_label})"),
        f"* 접속 모드: {mode_label} ({_host_short(result.host)})",
        f"* 계좌 번호: {account_label(get_credentials())}",
        f"* 토큰 상태: {token_line}",
        f"* 호출 제한: {_rps_line(result.mode)}",
        f"* 자동 갱신: {'ON · login renewal 시각에 함께' if get_kis().get('auto_renewal', True) else 'OFF'}"
        f" (모드 {get_kis().get('renewal_mode', 'last')})",
        SEP,
        "[계좌 잔고 요약]",
        f"* D+2 예수금: {s.deposit_d2:,}원",
        f"* 총 매입금액: {s.total_purchase:,}원",
        f"* 총 평가금액: {s.total_evaluation:,}원 (평가손익: {s.eval_pnl:+,}원, {s.eval_pnl_pct:+.2f}%)",
        f"* 보유 종목수: {s.position_count}종목",
        "> kis r · kis srch · kis buy (키움 r/buy 와 동일 접두사)",
    ]
    return "\n".join(lines)


def format_status() -> str:
    from trading.report_format import section_title

    if not is_logged_in():
        return "한투 세션이 없습니다. kis login paper | kis login real"
    creds = get_credentials()
    mode = get_mode() or "?"
    exp = get_expires_at()
    exp_text = exp.strftime("%Y-%m-%d %H:%M:%S") if exp else "-"
    cache = "캐시 토큰" if token_from_cache() else "신규 발급 세션"
    lines = [
        *section_title(1, "한국투자증권 세션"),
        f"* 모드: {_MODE_LABEL.get(mode, mode)}",
        f"* 계좌: {account_label(creds)}",
        f"* 토큰 만료: {exp_text} ({cache})",
        f"* 호출 제한: {_rps_line(mode)}",
        "* 미러: r·srch·buy·sell·anal·flow·live·cond·recmtotal + 공통 설정 명령",
        f"* WS 접속키: {'세션에 있음' if get_approval_key() else '미발급'}",
    ]
    return "\n".join(lines)


def _parse_order_qty(token: str, pdno: str) -> int:
    t = token.strip().lower()
    if t == "all":
        from kis.kis_order import holding_qty

        qty = holding_qty(pdno)
        if qty < 1:
            raise KisSessionError(f"보유 수량 없음 ({pdno})")
        return qty
    if not t.isdigit():
        raise KisSessionError(f"수량은 정수 또는 all: {token}")
    qty = int(t)
    if qty < 1:
        raise KisSessionError("수량은 1주 이상")
    return qty


def _parse_limit_price(extra: list[str]) -> int | None:
    if not extra:
        return None
    if len(extra) != 1 or not extra[0].isdigit():
        raise KisSessionError("지정가는 마지막에 정수 가격 하나만 입력하세요.")
    price = int(extra[0])
    if price < 1:
        raise KisSessionError("지정가는 1원 이상")
    return price


def format_order_result(result) -> str:
    from kis.kis_order import CashOrderResult
    from trading.report_format import section_title

    assert isinstance(result, CashOrderResult)
    side_ko = "매수" if result.side == "buy" else "매도"
    kind = f"지정가 {result.ord_unpr:,}원" if result.ord_dvsn == "00" else "시장가"
    lines = [
        *section_title(1, f"한투 주문 · {side_ko}"),
        f"* 종목: {result.pdno} · {result.qty:,}주 · {kind}",
        f"* 주문번호: {result.order_no or '-'} (시각 {result.order_time or '-'})",
        f"* 메시지: {result.msg}",
        "> kis r",
    ]
    return "\n".join(lines)


def _handle_order(side: str, tokens: list[str]) -> str:
    from kis.kis_order import order_cash_buy, order_cash_sell

    if len(tokens) < 2:
        return "사용법: kis buy {코드} {수량} [지정가] | kis sell {코드} {수량|all} [지정가]"
    pdno = tokens[0]
    try:
        qty = _parse_order_qty(tokens[1], pdno.zfill(6))
        limit = _parse_limit_price(tokens[2:])
    except KisSessionError as exc:
        return f"한투 주문 오류: {exc}"
    try:
        if side == "buy":
            result = order_cash_buy(pdno, qty, limit_price=limit)
        else:
            result = order_cash_sell(pdno, qty, limit_price=limit)
        return format_order_result(result)
    except KisSessionError as exc:
        return f"한투 주문 실패: {exc}"


def handle_kis(command: str) -> str:
    from telegram.commands.kis_bridge import dispatch_kis_mirror, kis_usage

    text = command.strip().lstrip("/")
    lower = text.lower()
    if lower in ("kis", "한투", "kis help"):
        return kis_usage()
    if lower.startswith("kis "):
        rest = text[4:].strip()
    elif text.startswith("한투"):
        rest = text[2:].strip()
    else:
        return kis_usage()
    if not rest:
        return kis_usage()
    out = dispatch_kis_mirror(rest)
    if out is None:
        from telegram.commands.kis_bridge import _unsupported

        head = rest.split()[0].lower()
        return _unsupported(head, rest) + "\n\n" + kis_usage()
    return out