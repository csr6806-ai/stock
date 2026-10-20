"""상위 종목 순위 조회 명령어 핸들러"""

from utils import session
from api.ka10032 import fn_ka10032
from api.ka10027 import fn_ka10027
from api.ka10030 import fn_ka10030
from api.ka00198 import fn_ka00198


def handle_rank_menu() -> str:
    """rank 메뉴 출력"""
    return """=== 상위 종목 조회 메뉴 ===
1. 거래대금 상위 20위
2. 상승률 상위 20위
3. 거래량 상위 20위
4. 인기검색 상위 20위
사용법: rank {번호} (예: rank 2)"""


def handle_rank(rank_type: str) -> str:
    """
    rank {번호} 처리
    
    Args:
        rank_type: "1" ~ "4"
    
    Returns:
        포맷팅된 상위 20개 종목 리스트 또는 에러 메시지
    """
    # 토큰 확인
    token = session.get_token()
    host_url = session.get_host_url()
    
    if not token or not host_url:
        return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."
    
    try:
        if rank_type == "1":
            return _handle_rank_trading_value(host_url, token)
        elif rank_type == "2":
            return _handle_rank_fluct_rate(host_url, token)
        elif rank_type == "3":
            return _handle_rank_trading_volume(host_url, token)
        elif rank_type == "4":
            return _handle_rank_popular_search(host_url, token)
        else:
            return "사용법: rank {1~4} (예: rank 2)"
    
    except Exception as e:
        return f"조회 중 오류 발생: {str(e)}"


def _handle_rank_trading_value(host: str, token: str) -> str:
    """거래대금 상위 20위"""
    result = fn_ka10032(host, token)
    
    if result.get("return_code") != 0:
        return f"조회 실패: {result.get('return_msg', '알 수 없는 오류')}"
    
    # ⚠️ ka10032는 trde_prica_upper 배열 사용!
    items = result.get("trde_prica_upper", [])[:20]
    if not items:
        return "데이터가 없습니다."
    
    # 포맷팅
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
    """상승률 상위 20위"""
    result = fn_ka10027(host, token)
    
    if result.get("return_code") != 0:
        return f"조회 실패: {result.get('return_msg', '알 수 없는 오류')}"
    
    items = result.get("result_list", [])[:20]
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
    """거래량 상위 20위"""
    result = fn_ka10030(host, token)
    
    if result.get("return_code") != 0:
        return f"조회 실패: {result.get('return_msg', '알 수 없는 오류')}"
    
    items = result.get("tdy_trde_qty_upper", [])[:20]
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
    """인기검색 상위 20위"""
    result = fn_ka00198(host, token, qry_tp="4")  # 당일 누적
    
    if result.get("return_code") != 0:
        return f"조회 실패: {result.get('return_msg', '알 수 없는 오류')}"
    
    # ⚠️ item_inq_rank 사용! (result_list가 아님!)
    items = result.get("item_inq_rank", [])[:20]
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
