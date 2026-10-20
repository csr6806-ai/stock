from utils.stock_blacklist import add_code, format_list, remove_by_reference


def handle_blacklist_add(stk_cd_raw: str) -> str:
    ok, msg = add_code(stk_cd_raw)
    return msg


def handle_blacklist_list() -> str:
    return format_list()


def handle_blacklist_remove(arg: str) -> str:
    _ok, msg = remove_by_reference(arg)
    return msg
