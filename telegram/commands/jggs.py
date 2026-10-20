import re

from api.ka10171 import fn_ka10171, parse_condition_entries
from utils import session
from utils.condition_names import condition_label
from trading.jggs_stream import (
    start_jggs_auto,
    start_jggs_test,
    stop_jggs_auto,
    stop_jggs_test,
)
from utils.jggs_assignments import (
    add_item,
    clear_all_items,
    list_items,
    remove_item_by_index,
    update_item_names,
)

STOCK_CODE_PLACEHOLDER = re.compile(r"\(\s*\)")


def _has_stock_placeholder(command: str) -> bool:
    return STOCK_CODE_PLACEHOLDER.search(command) is not None


def _return_code_ok(code) -> bool:
    if code is None:
        return False
    return str(code) in ("0", "0.0")


def _fetch_condition_map() -> dict[str, str] | None:
    if not session.get_token() or not session.get_host_url():
        return None
    try:
        result = fn_ka10171()
    except Exception:
        return None
    if not _return_code_ok(result.get("return_code")):
        return None
    return {seq: name for seq, name in parse_condition_entries(result)}


def _resolve_cond_name(cond_seq: str, cond_map: dict[str, str] | None) -> str:
    if not cond_map:
        return ""
    return cond_map.get(str(cond_seq), "")


def _items_with_names(items: list[dict]) -> list[dict]:
    cond_map = _fetch_condition_map()
    if not cond_map:
        return items

    updated = False
    for item in items:
        seq = str(item.get("cond_seq", ""))
        name = _resolve_cond_name(seq, cond_map)
        if name and item.get("cond_name") != name:
            item["cond_name"] = name
            updated = True
    if updated:
        update_item_names(items)
    return items


def handle_jggs_add(cond_seq_raw: str, command: str) -> str:
    cond_seq = cond_seq_raw.strip()
    command = command.strip()
    if not cond_seq:
        return "조건식 번호를 입력해 주세요. (예: jggs add 0 buy ( ) max 100000)"
    if not command:
        return "명령어를 입력해 주세요. (예: jggs add 0 buy ( ) max 100000)"

    if not _has_stock_placeholder(command):
        return (
            "명령에 종목 코드 자리 `( )` 또는 `()`를 포함해 주세요.\n"
            "예: jggs add 0 buy ( ) max 100000"
        )

    cond_map = _fetch_condition_map()
    if cond_map is not None and str(cond_seq) not in cond_map:
        return (
            f"조건식 번호 {cond_seq}을(를) 찾을 수 없습니다. "
            "cond 로 목록을 확인한 뒤 다시 시도하세요."
        )
    cond_name = _resolve_cond_name(cond_seq, cond_map)

    add_item(cond_seq, command, cond_name)
    return (
        "조건검색 명령 배정 목록에 추가했습니다.\n"
        f"{condition_label(cond_seq, cond_name)}\n→ {command}"
    )


def handle_jggs_list() -> str:
    items = _items_with_names(list_items())
    lines = ["=== 조건검색 명령 배정 ==="]

    if not items:
        lines.append("(등록된 항목 없음)")
        return "\n".join(lines)

    for idx, item in enumerate(items, start=1):
        cond_seq = item.get("cond_seq", "")
        command = item.get("command", "")
        lines.append(f"{idx}. {condition_label(cond_seq, item.get('cond_name', ''))}\n   → {command}")

    return "\n".join(lines)


def handle_jggs_clear() -> str:
    count = clear_all_items()
    if count == 0:
        return "비울 조건검색 명령 배정 목록이 없습니다."
    return f"조건검색 명령 배정 목록 {count}건을 모두 삭제했습니다."


def handle_jggs_test() -> str:
    return start_jggs_test()


def handle_stop_jggs_test() -> str:
    return stop_jggs_test()


def handle_start_jggs() -> str:
    return start_jggs_auto()


def handle_stop_jggs() -> str:
    return stop_jggs_auto()


def handle_jggs_remove(display_no_raw: str) -> str:
    try:
        display_no = int(display_no_raw.strip())
    except ValueError:
        return "일련번호는 정수로 입력해 주세요. (예: jggs remove 1)"

    items = list_items()
    if display_no < 1 or display_no > len(items):
        return (
            f"일련번호 {display_no} 항목을 찾을 수 없습니다. "
            "jggs list 로 목록을 확인하세요."
        )

    removed = items[display_no - 1]
    remove_item_by_index(display_no)
    label = condition_label(removed.get("cond_seq", ""), removed.get("cond_name", ""))
    command = removed.get("command", "")
    return (
        "조건검색 명령 배정 목록에서 삭제했습니다.\n"
        f"{display_no}. {label}\n   → {command}"
    )
