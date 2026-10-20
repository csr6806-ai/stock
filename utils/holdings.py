"""보유 종목 조회 (kt00004)."""

from __future__ import annotations

from utils.account import get_api_account_number
from utils.stock_blacklist import normalize_stk_cd


def _parse_qty(raw) -> int:
    try:
        return int(str(raw).replace(",", "").strip())
    except ValueError:
        return 0


def fetch_held_codes(host: str) -> set[str]:
    from api.kt00004 import fn_kt00004

    try:
        result = fn_kt00004(host, get_api_account_number())
    except Exception:
        return set()

    if result.get("return_code") not in (0, "0", None):
        return set()

    codes: set[str] = set()
    from utils.kt00004_fields import holdings_rows

    for item in holdings_rows(result):
        cd = normalize_stk_cd(str(item.get("stk_cd", "")))
        if not cd:
            continue
        if _parse_qty(item.get("rmnd_qty", "0")) > 0:
            codes.add(cd)
    return codes


def is_holding(stk_cd: str, held: set[str] | None = None, *, host: str | None = None) -> bool:
    code = normalize_stk_cd(stk_cd)
    if not code:
        return False
    if held is not None:
        return code in held
    if not host:
        from utils import session

        host = session.get_host_url()
    if not host:
        return False
    return code in fetch_held_codes(host)


def auto_buy_block_reason(
    stk_cd: str,
    held: set[str] | None = None,
    *,
    host: str | None = None,
) -> str | None:
    """자동 매수 시 이미 보유 중이면 사유 문자열."""
    if is_holding(stk_cd, held, host=host):
        code = normalize_stk_cd(stk_cd)
        return f"{code} 종목은 이미 보유 중이라 자동 매수하지 않습니다."
    return None


def max_holdings_block_reason(
    stk_cd: str,
    held: set[str] | None = None,
    *,
    host: str | None = None,
) -> str | None:
    """신규 종목 매수 시 보유 종목 수 상한."""
    from utils.settings import get_max_holdings

    limit = get_max_holdings()
    if limit <= 0:
        return None
    if is_holding(stk_cd, held, host=host):
        return None
    if held is None:
        if not host:
            from utils import session

            host = session.get_host_url()
        if not host:
            return None
        held = fetch_held_codes(host)
    if len(held) >= limit:
        return (
            f"보유 종목 수가 최대({limit}종)에 도달해 "
            f"신규 종목 매수를 하지 않습니다."
        )
    return None


def auto_trade_buy_block_reason(
    stk_cd: str,
    held: set[str] | None = None,
    *,
    host: str | None = None,
) -> str | None:
    """자동 매수: 보유 중복·보유 종목 수 상한."""
    blocked = auto_buy_block_reason(stk_cd, held, host=host)
    if blocked:
        return blocked
    return max_holdings_block_reason(stk_cd, held, host=host)
