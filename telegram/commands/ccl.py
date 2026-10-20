"""ccl pend — 미체결 주문 일괄 취소."""

from __future__ import annotations

import re

from api.ka10075 import fn_ka10075
from api.kt10000 import fn_kt10000_cancel_order
from utils import session


def _return_ok(code) -> bool:
    return code in (0, "0", None)


def _normalize_stk_cd(raw: str) -> str:
    value = str(raw).strip()
    if len(value) >= 7 and value[0].isalpha():
        return value[1:7]
    return value[-6:] if len(value) > 6 else value


def _resolve_orig_ord_no(item: dict) -> str:
    orig = str(item.get("orig_ord_no") or "").strip()
    ord_no = str(item.get("ord_no") or "").strip()
    if orig and orig not in ("0", "0000000", "00000000000000000000"):
        return orig.zfill(7)[-7:]
    return ord_no.zfill(7)[-7:]


def _stex_to_dmst(stex_tp: str) -> str:
    mapping = {"1": "KRX", "2": "NXT", "0": "KRX"}
    return mapping.get(str(stex_tp).strip(), "KRX")


def handle_ccl_pend(stk_query: str | None = None) -> str:
    if not session.get_token() or not session.get_host_url():
        return "로그인이 필요합니다."

    host = session.get_host_url()
    assert host is not None

    filter_cd: str | None = None
    filter_label = ""
    if stk_query and stk_query.strip():
        from utils.stock_lookup import resolve_stk_cd

        code, err = resolve_stk_cd(stk_query.strip(), host=host)
        if err:
            return err
        filter_cd = code
        filter_label = stk_query.strip()

    try:
        if filter_cd:
            pending = fn_ka10075(host, all_stk_tp="1", stk_cd=filter_cd)
        else:
            pending = fn_ka10075(host)
    except RuntimeError as exc:
        return str(exc)
    except Exception as exc:
        return f"미체결 조회 중 오류가 발생했습니다: {exc}"

    if not _return_ok(pending.get("return_code")):
        msg = pending.get("return_msg") or "알 수 없는 오류"
        return f"미체결 조회 실패: {msg}"

    rows = pending.get("oso") or []
    if filter_cd and not rows:
        return f"{filter_label}({filter_cd}) 미체결 주문이 없습니다."
    if not rows:
        return "현재 취소할 미체결 주문이 없습니다."

    seen: set[str] = set()
    targets: list[dict] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        orig = _resolve_orig_ord_no(item)
        stk_cd = _normalize_stk_cd(str(item.get("stk_cd") or ""))
        if not orig or not stk_cd:
            continue
        if filter_cd and stk_cd != filter_cd:
            continue
        key = f"{orig}:{stk_cd}"
        if key in seen:
            continue
        seen.add(key)
        targets.append(item)

    if not targets:
        if filter_cd:
            return f"{filter_label}({filter_cd}) 미체결 주문이 없습니다."
        return "현재 취소할 미체결 주문이 없습니다."

    ok_count = 0
    fail_count = 0
    if filter_cd:
        title = f"미체결 취소 — {filter_label}({filter_cd}) ({len(targets)}건)"
    else:
        title = f"미체결 일괄 취소 ({len(targets)}건)"
    lines: list[str] = [title, ""]

    for item in targets:
        orig = _resolve_orig_ord_no(item)
        stk_cd = _normalize_stk_cd(str(item.get("stk_cd") or ""))
        stk_nm = (item.get("stk_nm") or stk_cd).strip()
        dmst = _stex_to_dmst(str(item.get("stex_tp") or "1"))
        io_tp = (item.get("io_tp_nm") or "").strip()

        try:
            result = fn_kt10000_cancel_order(
                host,
                orig,
                stk_cd,
                cncl_qty=0,
                dmst_stex_tp=dmst,
            )
        except Exception as exc:
            fail_count += 1
            lines.append(f"  실패 {stk_nm} #{orig}: {exc}")
            continue

        if not _return_ok(result.get("return_code")):
            fail_count += 1
            msg = result.get("return_msg") or "알 수 없는 오류"
            lines.append(f"  실패 {stk_nm} #{orig} ({io_tp}): {msg}")
            continue

        ok_count += 1
        new_no = result.get("ord_no") or "-"
        lines.append(f"  성공 {stk_nm} #{orig} ({io_tp}) -> 취소주문 {new_no}")

    lines.append("")
    lines.append(f"완료: 성공 {ok_count}건 / 실패 {fail_count}건")
    return "\n".join(lines)


def handle_ccl_command(command: str) -> str | None:
    """ccl pend | ccl pend {종목코드|종목명}"""
    match = re.match(r"^ccl\s+pend(?:\s+(.*))?$", command.strip(), re.IGNORECASE)
    if not match:
        return None
    arg = (match.group(1) or "").strip()
    if not arg:
        return handle_ccl_pend()
    return handle_ccl_pend(arg)
