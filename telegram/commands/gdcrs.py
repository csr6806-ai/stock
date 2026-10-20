from api.ka10001 import fn_ka10001
from trading.golden_cross import start_golden_cross_monitor, stop_golden_cross_monitor
from utils import session
from utils.gdcrs_watchlist import (
    add_item,
    clear_all_items,
    list_items,
    remove_item_by_index,
    update_item_names,
)
from utils.settings import set_gdcrs_interval


def handle_start_gdcrs() -> str:
    return start_golden_cross_monitor()


def handle_stop_gdcrs() -> str:
    return stop_golden_cross_monitor()


def _resolve_stock_name(stk_cd: str) -> str:
    host_url = session.get_host_url()
    if not host_url:
        return ""

    try:
        result = fn_ka10001(host_url, stk_cd)
    except Exception:
        return ""

    if result.get("return_code") not in (0, "0", None):
        return ""

    return (result.get("stk_nm") or "").strip()


def _format_stock_label(stk_cd: str, stk_nm: str = "") -> str:
    stk_nm = stk_nm.strip()
    if stk_nm:
        return f"{stk_nm}({stk_cd})"
    return stk_cd


def _items_with_names(items: list[dict]) -> list[dict]:
    updated = False
    for item in items:
        if item.get("stk_nm"):
            continue
        stk_cd = item.get("stk_cd", "")
        if not stk_cd:
            continue
        stk_nm = _resolve_stock_name(stk_cd)
        if stk_nm:
            item["stk_nm"] = stk_nm
            updated = True
    if updated:
        update_item_names(items)
    return items


def handle_gdcrs_intv(short_raw: str, long_raw: str) -> str:
    result = set_gdcrs_interval(short_raw, long_raw)
    if result is None:
        return (
            "분봉 값은 1~60 사이의 정수이며, 단기 값은 장기 값보다 작아야 합니다.\n"
            "사용법: gdcrs intv {단기} {장기} (예: gdcrs intv 5 20)"
        )

    short, long = result
    return f"골든/데드크로스 분봉이 단기 {short}, 장기 {long}(으)로 설정되었습니다."


def handle_gdcrs_add(stk_cd_raw: str, amount_raw: str) -> str:
    from utils.stock_blacklist import trade_block_reason

    from utils.stock_lookup import resolve_stk_cd_query

    query = stk_cd_raw.strip()
    if not query:
        return "종목 코드 또는 종목명을 입력해 주세요. (예: gdcrs add 삼성전자 100000)"

    stk_cd, err = resolve_stk_cd_query(query)
    if err:
        return err

    blocked = trade_block_reason(stk_cd)
    if blocked:
        return blocked

    try:
        amount = int(amount_raw.strip())
    except ValueError:
        return "금액은 정수로 입력해 주세요. (예: gdcrs add 005930 100000)"

    if amount <= 0:
        return "금액은 1원 이상이어야 합니다."

    stk_nm = _resolve_stock_name(stk_cd)
    add_item(stk_cd, amount, stk_nm)
    label = _format_stock_label(stk_cd, stk_nm)
    return f"골든크로스 목록에 추가했습니다.\n{label} / {amount:,}원"


def handle_gdcrs_list() -> str:
    items = _items_with_names(list_items())
    lines = ["=== 골든크로스 종목 ==="]

    if not items:
        lines.append("(등록된 종목 없음)")
        return "\n".join(lines)

    for idx, item in enumerate(items, start=1):
        stk_cd = item.get("stk_cd", "")
        stk_nm = item.get("stk_nm", "")
        amount = item.get("amount", 0)
        label = _format_stock_label(stk_cd, stk_nm)
        lines.append(f"{idx}. {label} - {amount:,}원")

    return "\n".join(lines)


def handle_gdcrs_clear() -> str:
    count = clear_all_items()
    if count == 0:
        return "비울 골든크로스 목록이 없습니다."
    return f"골든크로스 목록 {count}건을 모두 삭제했습니다."


def handle_gdcrs_remove(display_no_raw: str) -> str:
    try:
        display_no = int(display_no_raw.strip())
    except ValueError:
        return "번호는 정수로 입력해 주세요. (예: gdcrs remove 1)"

    items = list_items()
    if display_no < 1 or display_no > len(items):
        return f"번호 {display_no} 항목을 찾을 수 없습니다. gdcrs list 로 목록을 확인하세요."

    removed = items[display_no - 1]
    remove_item_by_index(display_no)
    stk_cd = removed.get("stk_cd", "")
    stk_nm = removed.get("stk_nm", "") or _resolve_stock_name(stk_cd)
    amount = removed.get("amount", 0)
    label = _format_stock_label(stk_cd, stk_nm)
    return f"골든크로스 목록에서 삭제했습니다.\n{display_no}. {label} - {amount:,}원"
