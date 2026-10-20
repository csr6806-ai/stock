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
        lines.append(f"{idx}. {label}")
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

    rows = [
        ("예수금", entr, "원"),
        ("주문가능금액", ord_alow, "원"),
        ("출금가능금액", pymn_alow, "원"),
        ("D+2추정예수금", pick_field(result, "d2_entra", "d2entra"), "원"),
        ("유가잔고평가액", pick_field(result, "tot_est_amt", "evlt_amt"), "원"),
        ("예탁자산평가액", pick_field(result, "aset_evlt_amt", "tot_evlt_amt", "prsm_dpst_aset_amt"), "원"),
        ("총매입금액", pick_field(result, "tot_pur_amt", "tot_buy_amt"), "원"),
    ]
    for label, raw, unit in rows:
        if not raw:
            continue
        lines.append(f"* {label}: {_format_number(raw)}{unit}")

    lines.extend(_profit_lines(result, realized))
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


def _num(raw) -> float:
    try:
        return abs(float(str(raw or "0").replace(",", "").strip() or 0))
    except ValueError:
        return 0.0


def _holding_value(item: dict) -> float:
    """보유 종목 평가금액 — evlt_amt, 없으면 현재가 × 보유수량 (비중 계산용)."""
    value = _num(pick_field(item, "evlt_amt"))
    return value or _num(item.get("cur_prc")) * _num(item.get("rmnd_qty"))


def build_report_message(
    result: dict, host_url: str, *, deposit: dict | None = None
) -> str:
    if deposit is None:
        deposit = _fetch_deposit_detail(host_url)
    info = _account_summary_lines(result, deposit, fetch_realized_pnl(host_url))
    holdings = holdings_rows(result)
    info += [SEP, "[보유 종목 현황] (비중 높은 순)" if holdings else "[보유 종목 현황]", SEP]
    if not holdings:
        info.append("* (없음)")
    else:
        ranked = sorted(((item, _holding_value(item)) for item in holdings), key=lambda x: x[1], reverse=True)
        total_value = sum(value for _, value in ranked)
        for idx, (item, value) in enumerate(ranked, 1):
            stk_nm = pick_field(item, "stk_nm") or "-"
            stk_cd = pick_field(item, "stk_cd")
            qty = _format_number(item.get("rmnd_qty", ""))
            cur = _format_number(item.get("cur_prc", ""))
            avg = _format_number(item.get("avg_prc") or item.get("buy_uv") or "")
            pl = _format_number(holding_pl_amt(item))
            rt = holding_pl_rt(item) or "-"
            evlt = pick_field(item, "evlt_amt")
            weight = f" [비중: {value / total_value * 100:.2f}%]" if total_value > 0 else ""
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
