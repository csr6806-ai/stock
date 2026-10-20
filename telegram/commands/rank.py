"""상위 종목 순위 조회 명령어 핸들러"""

import re

from utils import session
from api.ka10032 import fn_ka10032
from api.ka10027 import fn_ka10027
from api.ka10030 import fn_ka10030
from api.ka00198 import fn_ka00198

STOCK_CODE_PLACEHOLDER = re.compile(r"\(\s*\)")
MAX_RANK_ITEMS = 20


def _has_stock_placeholder(command_template: str) -> bool:
    return STOCK_CODE_PLACEHOLDER.search(command_template) is not None


def _apply_stock_code(command_template: str, stk_cd: str) -> str:
    return STOCK_CODE_PLACEHOLDER.sub(stk_cd, command_template, count=1)


def handle_rank_menu() -> str:
    """rank 메뉴 출력"""
    return """=== 상위 종목 조회 메뉴 ===
1. 거래대금 상위 20위
2. 상승률 상위 20위
3. 거래량 상위 20위
4. 인기검색 상위 20위
사용법: rank {번호} (예: rank 2)
일괄 명령: rank {번호} cmd [{개수}] {명령} (개수 생략=20, 예: rank 2 cmd buy () max 500000)"""


def _get_rank_items(rank_type: str, host: str, token: str) -> tuple[list[dict], str | None]:
    if rank_type == "1":
        result = fn_ka10032(host, token)
        items = result.get("trde_prica_upper", [])
    elif rank_type == "2":
        result = fn_ka10027(host, token)
        items = result.get("pred_pre_flu_rt_upper") or result.get("result_list", [])
    elif rank_type == "3":
        result = fn_ka10030(host, token)
        items = result.get("tdy_trde_qty_upper", [])
    elif rank_type == "4":
        result = fn_ka00198(host, token, qry_tp="4")
        items = result.get("item_inq_rank", [])
    else:
        return [], "사용법: rank {1~4} (예: rank 2)"

    if result.get("return_code") not in (0, "0", None):
        return [], f"조회 실패: {result.get('return_msg', '알 수 없는 오류')}"

    return items[:MAX_RANK_ITEMS], None


def fetch_rank_stock_codes(rank_type: str, count: int) -> tuple[list[str], str | None]:
    token = session.get_token()
    host_url = session.get_host_url()
    if not token or not host_url:
        return [], "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."

    items, error = _get_rank_items(rank_type, host_url, token)
    if error:
        return [], error
    if not items:
        return [], "데이터가 없습니다."

    codes: list[str] = []
    for item in items[:count]:
        stk_cd = str(item.get("stk_cd", "")).strip()
        if stk_cd:
            codes.append(stk_cd)

    if not codes:
        return [], "종목 코드를 가져오지 못했습니다."

    return codes, None


def handle_rank_cmd(rank_type: str, count: int, command_template: str) -> str:
    if rank_type not in ("1", "2", "3", "4"):
        return "사용법: rank {1~4} cmd {개수} {명령}"

    if count < 1 or count > MAX_RANK_ITEMS:
        return f"개수는 1~{MAX_RANK_ITEMS} 사이의 정수로 입력해 주세요."

    if not _has_stock_placeholder(command_template):
        return (
            "명령에 종목 코드 자리 `( )` 또는 `()`를 포함해 주세요.\n"
            "예: rank 4 cmd 15 gdcrs add () 100000"
        )

    codes, error = fetch_rank_stock_codes(rank_type, count)
    if error:
        return error

    from telegram.commands.dispatch import dispatch_command

    lines = [
        f"rank {rank_type} 상위 {len(codes)}개 종목에 명령 실행",
        "",
    ]

    for idx, stk_cd in enumerate(codes, 1):
        cmd = _apply_stock_code(command_template, stk_cd)
        reply = dispatch_command(cmd)
        if reply is None:
            lines.append(f"{idx}. {stk_cd}: (처리되지 않은 명령) {cmd}")
        else:
            first_line = reply.splitlines()[0] if reply else "(결과 별도 전송)"
            lines.append(f"{idx}. {stk_cd}: {first_line}")

    return "\n".join(lines)


def handle_rank(rank_type: str) -> str:
    token = session.get_token()
    host_url = session.get_host_url()

    if not token or not host_url:
        return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."

    try:
        if rank_type == "1":
            return _handle_rank_trading_value(host_url, token)
        if rank_type == "2":
            return _handle_rank_fluct_rate(host_url, token)
        if rank_type == "3":
            return _handle_rank_trading_volume(host_url, token)
        if rank_type == "4":
            return _handle_rank_popular_search(host_url, token)
        return "사용법: rank {1~4} (예: rank 2)"
    except Exception as exc:
        return f"조회 중 오류 발생: {exc}"


def _handle_rank_trading_value(host: str, token: str) -> str:
    items, error = _get_rank_items("1", host, token)
    if error:
        return error
    if not items:
        return "데이터가 없습니다."

    lines = [
        "거래대금 상위 20위",
        "",
        "순위 | 종목명(종목코드)     | 현재가   | 등락률  | 거래대금",
        "-" * 70,
    ]

    for idx, item in enumerate(items, 1):
        stk_nm = item.get("stk_nm", "")[:13]
        stk_cd = item.get("stk_cd", "")
        cur_prc = item.get("cur_prc", "").lstrip("+-") or "0"
        flu_rt = item.get("flu_rt", "0")
        trde_prica = item.get("trde_prica", "0")
        line = f"{idx:2d}. | {stk_nm:13s}({stk_cd:6s}) | {cur_prc:>7s} | {flu_rt:>6s}% | {trde_prica:>10s}"
        lines.append(line)

    return "\n".join(lines)


def _handle_rank_fluct_rate(host: str, token: str) -> str:
    items, error = _get_rank_items("2", host, token)
    if error:
        return error
    if not items:
        return "데이터가 없습니다."

    lines = [
        "상승률 상위 20위",
        "",
        "순위 | 종목명(종목코드)     | 현재가   | 등락률",
        "-" * 60,
    ]

    for idx, item in enumerate(items, 1):
        stk_nm = item.get("stk_nm", "")[:13]
        stk_cd = item.get("stk_cd", "")
        cur_prc = item.get("cur_prc", "").lstrip("+-") or "0"
        flu_rt = item.get("flu_rt", "0")
        line = f"{idx:2d}. | {stk_nm:13s}({stk_cd:6s}) | {cur_prc:>7s} | {flu_rt:>6s}%"
        lines.append(line)

    return "\n".join(lines)


def _handle_rank_trading_volume(host: str, token: str) -> str:
    items, error = _get_rank_items("3", host, token)
    if error:
        return error
    if not items:
        return "데이터가 없습니다."

    lines = [
        "거래량 상위 20위",
        "",
        "순위 | 종목명(종목코드)     | 현재가   | 등락률  | 거래량",
        "-" * 65,
    ]

    for idx, item in enumerate(items, 1):
        stk_nm = item.get("stk_nm", "")[:13]
        stk_cd = item.get("stk_cd", "")
        cur_prc = item.get("cur_prc", "").lstrip("+-") or "0"
        flu_rt = item.get("flu_rt", "0")
        trde_qty = item.get("trde_qty", "0")
        line = f"{idx:2d}. | {stk_nm:13s}({stk_cd:6s}) | {cur_prc:>7s} | {flu_rt:>6s}% | {trde_qty:>10s}"
        lines.append(line)

    return "\n".join(lines)


def _handle_rank_popular_search(host: str, token: str) -> str:
    items, error = _get_rank_items("4", host, token)
    if error:
        return error
    if not items:
        return "데이터가 없습니다."

    lines = [
        "인기검색 상위 20위",
        "",
        "순위 | 종목명(종목코드)     | 현재가   | 등락률",
        "-" * 60,
    ]

    for idx, item in enumerate(items, 1):
        stk_nm = item.get("stk_nm", "")[:13]
        stk_cd = item.get("stk_cd", "")
        past_prc = item.get("past_curr_prc", "").lstrip("+-") or "0"
        chgr = item.get("base_comp_chgr", "0")
        line = f"{idx:2d}. | {stk_nm:13s}({stk_cd:6s}) | {past_prc:>7s} | {chgr:>6s}%"
        lines.append(line)

    return "\n".join(lines)
