"""report / r — 계좌 평가·보유·미체결."""

from __future__ import annotations

from trading.realized_pnl import REALIZED_DAYS, RealizedPnl, fetch_realized_pnl
from trading.report_format import SEP, section_title
from utils.account import (
    api_host_label,
    config_vs_token_account_message,
    get_api_account_number,
    get_trading_mode_label,
)
from api.ka10075 import fn_ka10075
from api.kt00001 import fn_kt00001
from api.kt00004 import fn_kt00004
from utils import session
from utils.formatters import abs_int, format_won_clear, to_float
from utils.kt00004_fields import (
    holding_pl_amt,
    holding_pl_rt,
    holdings_rows,
    pick_field,
)


def _return_ok(code) -> bool:
    if code is None:
        return True
    return str(code) in ("0", "0.0")


def _format_number(raw) -> str:
    text = str(raw or "").replace(",", "").strip()
    if not text:
        return "-"
    try:
        if "." in text:
            val = float(text)
            if val == int(val):
                return f"{int(val):,}"
            return f"{val:,.2f}"
        return f"{int(text):,}"
    except ValueError:
        return text or "-"


def _format_time_hms(raw: str) -> str:
    s = str(raw or "").strip()
    if len(s) >= 6 and s[:6].isdigit():
        s = s[:6]
        return f"{s[0:2]}:{s[2:4]}:{s[4:6]}"
    return s or "-"


def _format_unsettled_section(host_url: str) -> list[str]:
    lines: list[str] = [SEP, "[미체결 주문]", SEP]
    try:
        result = fn_ka10075(host_url)
    except RuntimeError as exc:
        lines.append(f"* (조회 불가: {exc})")
        return lines
    except Exception as exc:
        lines.append(f"* (조회 오류: {exc})")
        return lines

    if not _return_ok(result.get("return_code")):
        msg = result.get("return_msg") or "알 수 없는 오류"
        lines.append(f"* (조회 실패: {msg})")
        return lines

    rows = result.get("oso") or []
    if not rows:
        lines.append("* (없음)")
        return lines

    from utils.stock_lookup import is_trading_halted

    for idx, item in enumerate(rows, 1):
        stk_nm = (item.get("stk_nm") or "").strip()
        stk_cd = (item.get("stk_cd") or "").strip()
        label = f"{stk_nm} ({stk_cd})" if stk_nm else stk_cd or "-"
        io_tp = (item.get("io_tp_nm") or "").strip()
        trde = (item.get("trde_tp") or "").strip()
        oso_qty = _format_number(item.get("oso_qty", ""))
        ord_pric = _format_number(item.get("ord_pric", ""))
        ord_qty = _format_number(item.get("ord_qty", ""))
        ord_no = (item.get("ord_no") or "").strip()
        tm = _format_time_hms(item.get("tm", ""))
        side = io_tp or trde or "-"
        price = f"{ord_pric}원" if ord_pric not in ("0", "-") else (trde or "시장가")
        halt = ""
        try:
            if stk_cd and is_trading_halted(stk_cd, host=host_url):
                halt = " · 거래정지(재주문 중단 대상)"
        except Exception:
            halt = ""
        lines.append(f"{idx}. {label}{halt}")
        lines.append(f" - {side} | 미체결 {oso_qty}주 / 주문 {ord_qty}주 @ {price} | {tm} (#{ord_no})")

    return lines


def _fetch_deposit_detail(host_url: str) -> dict | None:
    try:
        detail = fn_kt00001(host_url, qry_tp="3")
    except Exception as exc:
        print(f"[report] 예수금 상세(kt00001) 조회 오류: {exc}", flush=True)
        return None
    if not _return_ok(detail.get("return_code")):
        print(
            f"[report] 예수금 상세 조회 실패: {detail.get('return_msg')}",
            flush=True,
        )
        return None
    return detail


def _account_summary_lines(
    result: dict, deposit: dict | None = None, realized: RealizedPnl | None = None
) -> list[str]:
    acnt_nm = pick_field(result, "acnt_nm")
    try:
        configured_acnt = get_api_account_number()
    except RuntimeError:
        configured_acnt = ""
    resp_acnt = pick_field(result, "acnt_no")
    acnt_no = resp_acnt or configured_acnt
    brch = pick_field(result, "brch_nm")

    mode_label = get_trading_mode_label()
    lines = [
        *section_title(1, f"일일 계좌 분석 리포트 (Daily PnL Report · {mode_label})"),
        "[계좌 현황 요약]",
        f"* 조회 API: {api_host_label()}",
    ]
    if configured_acnt:
        lines.append(f"* 조회 계좌(HTS 8자리): {configured_acnt}")
    mismatch = config_vs_token_account_message()
    if mismatch:
        lines.append(f"> {mismatch}")
    elif resp_acnt and configured_acnt and resp_acnt != configured_acnt:
        lines.append(f"> 응답 계좌({resp_acnt})와 조회 계좌가 다릅니다.")
    if acnt_nm:
        lines.append(f"* 계좌명: {acnt_nm} (계좌번호: {acnt_no})")
    else:
        lines.append(f"* 계좌번호: {acnt_no}")
    if brch:
        lines.append(f"* 지점: {brch}")

    src = deposit or {}
    entr = pick_field(src, "entr") or pick_field(result, "entr", "dbst_bal")
    ord_alow = pick_field(src, "ord_alow_amt")
    pymn_alow = pick_field(src, "pymn_alow_amt")
    d2 = pick_field(result, "d2_entra", "d2entra") or pick_field(src, "d2_entra", "d2entra", "entr_d2")
    stock_eval_raw = pick_field(result, "tot_est_amt", "evlt_amt")
    aset_raw = pick_field(result, "aset_evlt_amt", "tot_evlt_amt", "prsm_dpst_aset_amt")
    purchase_raw = pick_field(result, "tot_pur_amt", "tot_buy_amt")

    lines.extend(
        _asset_composition_lines(
            cash_entr=entr,
            cash_d2=d2,
            stock_eval=stock_eval_raw,
            aset_api=aset_raw,
            purchase=purchase_raw,
            holdings=holdings_rows(result),
            ord_alow=ord_alow,
            pymn_alow=pymn_alow,
        )
    )

    lines.extend(_profit_lines(result, realized))
    return lines


def _asset_composition_lines(
    *,
    cash_entr: str,
    cash_d2: str,
    stock_eval: str,
    aset_api: str,
    purchase: str,
    holdings: list,
    ord_alow: str = "",
    pymn_alow: str = "",
) -> list[str]:
    """주식·현금 잔고를 한눈에 보이도록 자산 구성 블록을 만든다.

    총자산 본문은 당일 예수금(D+0)+주식평가로 표기한다.
    D+2는 결제 반영 추정이라 당일 체감 총액보다 커 보일 수 있어 참고 줄로 분리한다.
    """
    cash_d0 = abs_int(cash_entr)
    cash_settle = abs_int(cash_d2) if cash_d2 else 0
    stocks = abs_int(stock_eval)
    if stocks <= 0 and holdings:
        stocks = int(round(sum(_holding_value(item) for item in holdings)))
    purchase_i = abs_int(purchase)
    aset_i = abs_int(aset_api)
    ord_i = abs_int(ord_alow) if ord_alow else 0

    # 당일기준(체감) = 주식 + 예수금(D+0). D+2 합산은 참고만.
    total_day = stocks + cash_d0
    total_d2 = stocks + cash_settle if cash_settle else total_day
    if total_day <= 0 and aset_i > 0:
        total_day = aset_i

    lines: list[str] = []
    if total_day > 0:
        stock_pct = (stocks / total_day * 100) if total_day else 0.0
        cash_pct = (cash_d0 / total_day * 100) if total_day else 0.0
        lines.append(
            f"* 총자산(당일기준): {format_won_clear(total_day)}"
            f" = 주식 {format_won_clear(stocks)} ({stock_pct:.1f}%)"
            f" + 예수금(D+0) {format_won_clear(cash_d0)} ({cash_pct:.1f}%)"
        )
        if cash_settle and cash_settle != cash_d0:
            lines.append(
                f"* D+2추정예수금: {format_won_clear(cash_settle)}"
                f" · D+2합산참고 {format_won_clear(total_d2)}"
                f" (결제반영·당일기준과 다를 수 있음)"
            )
        elif cash_settle:
            lines.append(f"* D+2추정예수금: {format_won_clear(cash_settle)}")
        if ord_i:
            lines.append(f"* 주문가능: {format_won_clear(ord_i)}")
    else:
        for label, raw in (
            ("예수금(D+0)", cash_entr),
            ("D+2추정예수금", cash_d2),
            ("유가잔고평가액", stock_eval),
        ):
            if raw:
                lines.append(f"* {label}: {format_won_clear(raw)}")

    if purchase_i > 0:
        lines.append(
            f"* 총매입금액: {format_won_clear(purchase_i)}"
            f" (주식 평가 {format_won_clear(stocks)})"
        )
    elif stocks > 0 and total_day <= 0:
        lines.append(f"* 유가잔고평가액: {format_won_clear(stocks)}")
    if aset_i > 0 and aset_i not in (total_day, total_d2):
        lines.append(f"* 예탁자산평가액(API): {format_won_clear(aset_i)}")
    if pymn_alow:
        lines.append(f"* 출금가능금액: {format_won_clear(pymn_alow)}")
    return lines


def _won(value: float) -> str:
    return f"{round(value):+,}원"


def _profit_lines(result: dict, realized: RealizedPnl | None) -> list[str]:
    holdings = holdings_rows(result)
    unrealized = 0.0
    for item in holdings:
        try:
            unrealized += float(str(holding_pl_amt(item) or "0").replace(",", ""))
        except ValueError:
            pass
    lines = []
    if realized is None:
        lines.append("* 실현손익: 조회 실패 (ka10074)")
    else:
        sell = f" (매도 {realized.today_sell:,.0f}원)" if realized.today_sell else ""
        month_sell = f" (매도 {realized.month_sell:,.0f}원)" if realized.month_sell else ""
        lines += [
            f"* 당일 실현 손익: {_won(realized.today)}{sell}",
            f"* 당일 수익률: {realized.today_rate:+.2f}%",
            f"* 당월 실현 손익: {_won(realized.month)}{month_sell}",
            f"* 누적 실현 손익: {_won(realized.total)} ({realized.since:%Y-%m-%d}~, 최근 {REALIZED_DAYS}일)",
        ]
    if holdings:
        lines.append(f"* 보유 평가손익: {_won(unrealized)} ({len(holdings)}종목, 미실현)")
    return lines


def _holding_value(item: dict) -> float:
    """보유 종목 평가금액 — evlt_amt, 없으면 현재가 × 보유수량 (비중 계산용)."""
    value = to_float(pick_field(item, "evlt_amt"), absolute=True)
    return value or to_float(item.get("cur_prc"), absolute=True) * to_float(item.get("rmnd_qty"), absolute=True)


def _cash_balance(result: dict, deposit: dict | None) -> int:
    """비중·당일기준 총자산용 현금 — 예수금(D+0) 우선, 없으면 D+2."""
    src = deposit or {}
    entr = pick_field(src, "entr") or pick_field(result, "entr", "dbst_bal")
    if entr:
        return abs_int(entr)
    d2 = pick_field(result, "d2_entra", "d2entra") or pick_field(src, "d2_entra", "d2entra", "entr_d2")
    return abs_int(d2)


def build_report_message(
    result: dict, host_url: str, *, deposit: dict | None = None
) -> str:
    if deposit is None:
        deposit = _fetch_deposit_detail(host_url)
    info = _account_summary_lines(result, deposit, fetch_realized_pnl(host_url))
    holdings = holdings_rows(result)
    info += [SEP, "[보유 종목 현황] (계좌 비중 높은 순)" if holdings else "[보유 종목 현황]", SEP]
    if not holdings:
        info.append("* (없음)")
    else:
        ranked = sorted(((item, _holding_value(item)) for item in holdings), key=lambda x: x[1], reverse=True)
        stock_total = sum(value for _, value in ranked)
        cash = _cash_balance(result, deposit)
        account_total = stock_total + cash
        if account_total <= 0:
            account_total = stock_total
        if cash > 0 and account_total > 0:
            info.append(
                f"* 참고: 비중 = 종목평가 ÷ 전체자산(주식 {int(round(stock_total)):,} + 현금 {cash:,})"
                f" · 현금잔고 비중 {cash / account_total * 100:.1f}%"
            )
        for idx, (item, value) in enumerate(ranked, 1):
            stk_nm = pick_field(item, "stk_nm") or "-"
            stk_cd = pick_field(item, "stk_cd")
            qty = _format_number(item.get("rmnd_qty", ""))
            cur = _format_number(item.get("cur_prc", ""))
            avg = _format_number(item.get("avg_prc") or item.get("buy_uv") or "")
            pl = _format_number(holding_pl_amt(item))
            rt = holding_pl_rt(item) or "-"
            evlt = pick_field(item, "evlt_amt")
            if account_total > 0:
                weight = f" [계좌비중: {value / account_total * 100:.2f}%]"
            elif stock_total > 0:
                weight = f" [비중: {value / stock_total * 100:.2f}%]"
            else:
                weight = ""
            info.append(f"{idx}. {stk_nm} ({stk_cd}){weight}")
            info.append(f" - 보유 수량: {qty}주 / 매입가: {avg}원" if avg != "-" else f" - 보유 수량: {qty}주")
            evlt_part = f" / 평가 {_format_number(evlt)}원" if evlt else ""
            info.append(f" - 현재가: {cur}원 / 손익: {pl}원 / 수익률: {rt}%{evlt_part}")

    info.extend(_format_unsettled_section(host_url))
    return "\n".join(info)


_TELEGRAM_TEXT_LIMIT = 3900


def fetch_account_report_text() -> str | None:
    """kt00004 기준 잔고·보유·미체결 문자열. 실패 시 None (체결 알림용)."""
    host_url = session.get_host_url()
    if not host_url or not session.get_token():
        return None
    try:
        acnt = get_api_account_number()
        result = fn_kt00004(host_url, acnt)
        deposit = _fetch_deposit_detail(host_url)
    except Exception as exc:
        print(f"[report] 체결 후 잔고 조회 오류: {exc}", flush=True)
        return None
    if not _return_ok(result.get("return_code")):
        print(
            f"[report] 체결 후 잔고 조회 실패: {result.get('return_msg')}",
            flush=True,
        )
        return None
    text = build_report_message(result, host_url, deposit=deposit)
    if len(text) > _TELEGRAM_TEXT_LIMIT:
        return text[:_TELEGRAM_TEXT_LIMIT] + "\n...(생략)"
    return text


def handle_report() -> str:
    host_url = session.get_host_url()
    if not host_url:
        return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."

    if not session.get_token():
        return "로그인이 필요합니다."

    try:
        acnt = get_api_account_number()
        result = fn_kt00004(host_url, acnt)
    except RuntimeError as exc:
        return str(exc)
    except Exception as exc:
        return f"계좌 정보 조회 중 오류가 발생했습니다: {exc}"

    if not _return_ok(result.get("return_code")):
        return f"계좌 정보 조회 실패: {result.get('return_msg', '알 수 없는 오류')}"

    return build_report_message(result, host_url)
