import re

STOCK_CODE_PLACEHOLDER = re.compile(r"\(\s*\)")


def apply_stock_code(command_template: str, stk_cd: str) -> str:
    return STOCK_CODE_PLACEHOLDER.sub(stk_cd, command_template, count=1)
