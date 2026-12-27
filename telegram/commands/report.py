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
from utils.formatters import abs_int, to_float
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
    """주식·현금 잔고를 한눈에 보이도록 자산 구성 블록을 만든다."""
    cash_now = abs_int(cash_entr)
    cash = abs_int(cash_d2) if cash_d2 else cash_now
    stocks = abs_int(stock_eval)
    if stocks <= 0 and holdings:
        stocks = sum(_holding_value(item) for item in holdings)
        stocks = int(round(stocks))
    purchase_i = abs_int(purchase)
    aset_i = abs_int(aset_api)
    # 전체 = 주식평가 + 현금잔고(D+2 우선). API 예탁자산이 더 크면 참고용으로만 표시
    total = stocks + cash
    if total <= 0 and aset_i > 0:
        total = aset_i

    lines: list[str] = []
    if total > 0:
        stock_pct = stocks / total * 100
        cash_pct = cash / total * 100
        lines.append(
            f"* 자산 구성: 전체 {total:,}원 = 주식 {stocks:,}원 ({stock_pct:.1f}%)"
            f" + 현금잔고 {cash:,}원 ({cash_pct:.1f}%)"
        )
        lines.append(
            f"* 현금잔고: D+2 {cash:,}원"
            + (f" · 주문가능 {_format_number(ord_alow)}원" if ord_alow else "")
        )
        # D+0 예수금은 미결제 매수 대금이 빠지기 전이라 D+2·주문가능보다 크게 보일 수 있다.
        if cash_now and cash_d2 and cash_now != cash:
            if cash_now > cash:
                lines.append(
                    f"* 결제 전 예수금(D+0): {cash_now:,}원"
                    " — 미결제 매수가 아직 빠지지 않아 실제 주문 가능 현금(D+2)보다 큼"
                )
            else:
                lines.append(f"* 예수금(D+0): {cash_now:,}원")
    else:
        # 폴백: 개별 필드만
        for label, raw in (
            ("예수금", cash_entr),
            ("D+2추정예수금", cash_d2),
            ("유가잔고평가액", stock_eval),
        ):
            if raw:
                lines.append(f"* {label}: {_format_number(raw)}원")

    if purchase_i > 0:
        lines.append(f"* 총매입금액: {purchase_i:,}원 (주식 평가 {stocks:,}원)")
    elif stocks > 0 and total <= 0:
        lines.append(f"* 유가잔고평가액: {stocks:,}원")
    # 모의 API 가 예탁자산 칸에 D+2 현금만 넣는 경우가 있어, 주식+현금 합과 다르면 참고로만 둔다.
    # 예탁자산이 현금잔고와 같고 주식이 있으면 총자산이 아니므로 표시하지 않는다.
    cash_like_aset = stocks > 0 and cash > 0 and abs(aset_i - cash) <= max(1_000, cash // 1000)
    if aset_i > 0 and total > 0 and aset_i != total and not cash_like_aset:
        lines.append(f"* 예탁자산평가액(API): {aset_i:,}원")
    if pymn_alow:
        lines.append(f"* 출금가능금액: {_format_number(pymn_alow)}원")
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
    """D+2 추정예수금 우선, 없으면 예수금."""
    src = deposit or {}
    d2 = pick_field(result, "d2_entra", "d2entra") or pick_field(src, "d2_entra", "d2entra", "entr_d2")
    entr = pick_field(src, "entr") or pick_field(result, "entr", "dbst_bal")
    return abs_int(d2) if d2 else abs_int(entr)


def _strategy_badge(code: str, meta_map: dict) -> tuple[str, str]:
    """보유 종목의 전략 배지와 집계용 전략명. 메타가 없으면 미지정."""
    from utils.formatters import normalize_stk_cd

    norm = normalize_stk_cd(code)
    meta = None
    if isinstance(meta_map, dict):
        for key in (norm, str(code or ""), f"A{norm}" if norm else ""):
            if key and isinstance(meta_map.get(key), dict):
                meta = meta_map.get(key)
                break
    if not isinstance(meta, dict):
        return "[전략: 미지정]", "미지정"
    name = str(meta.get("strategy_name") or meta.get("label") or meta.get("strategy_key") or "").strip()
    if name in ("", "default", "미지정"):
        return "[전략: 미지정]", "미지정"
    if name not in ("단타", "스윙", "역매공파"):
        name = "미지정"
        return "[전략: 미지정]", name
    seq_raw = meta.get("primary_cond_seq")
    seq = "" if seq_raw is None else str(seq_raw).strip()
    if not seq:
        matched = meta.get("matched_cond_seqs") or []
        if isinstance(matched, (list, tuple)) and matched and matched[0] is not None:
            seq = str(matched[0]).strip()
    badge = f"[전략: {name} #{seq}]" if seq else f"[전략: {name}]"
    return badge, name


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
        try:
            from trading.condition_strategy import load_position_strategy_meta

            meta_map = load_position_strategy_meta()
        except Exception:
            meta_map = {}
        if not isinstance(meta_map, dict):
            meta_map = {}
        strategy_order = ("단타", "스윙", "역매공파", "미지정")
        strategy_count = {name: 0 for name in strategy_order}
        strategy_value = {name: 0.0 for name in strategy_order}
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
            try:
                badge, strategy_name = _strategy_badge(stk_cd, meta_map)
            except Exception:
                badge, strategy_name = "[전략: 미지정]", "미지정"
            strategy_count[strategy_name] = strategy_count.get(strategy_name, 0) + 1
            strategy_value[strategy_name] = strategy_value.get(strategy_name, 0.0) + float(value or 0)
            info.append(f"{idx}. {stk_nm} ({stk_cd}){weight} {badge}")
            info.append(f" - 보유 수량: {qty}주 / 매입가: {avg}원" if avg != "-" else f" - 보유 수량: {qty}주")
            evlt_part = f" / 평가 {_format_number(evlt)}원" if evlt else ""
            info.append(f" - 현재가: {cur}원 / 손익: {pl}원 / 수익률: {rt}%{evlt_part}")
        base = account_total if account_total > 0 else stock_total
        bits = []
        for name in strategy_order:
            count = int(strategy_count.get(name) or 0)
            if count <= 0:
                continue
            pct = (strategy_value.get(name, 0.0) / base * 100.0) if base > 0 else 0.0
            bits.append(f"{name} {count}종목({pct:.1f}%)")
        if bits:
            info.append("> 전략별 보유: " + " / ".join(bits))

    info.extend(_format_unsettled_section(host_url))
    return "\n".join(info)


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

    try:
        from utils.account_quotes import save_account_quotes

        save_account_quotes(result)
    except Exception as exc:
        print(f"[report] 시세 스냅샷 저장 실패: {exc}", flush=True)

    return build_report_message(result, host_url)
