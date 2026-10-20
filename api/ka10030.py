"""당일거래량상위요청 (ka10030)
참조: /tr_docs/ka10030.md
URL: /api/dostk/rkinfo
메서드: POST
"""

from api.client import post_api


def fn_ka10030(host: str, token: str) -> dict:
    """
    거래량 상위 20개 종목 조회
    
    Args:
        host: API 호스트 URL
        token: 접근토큰
    
    Returns:
        {
            "result_list": [
                {
                    "stk_cd": "005930",
                    "stk_nm": "삼성전자",
                    "cur_prc": "70700",
                    "flu_rt": "+0.57",
                    "trde_qty": "50000000",  # 거래량
                    ...
                },
                ...
            ],
            "return_code": 0
        }
    """
    body = {
        "mrkt_tp": "000",          # 시장구분: 000=전체, 001=코스피, 101=코스닥
        "sort_tp": "1",            # 정렬: 1=거래량
        "mang_stk_incls": "0",     # 관리종목 포함
        "crd_tp": "0",
        "trde_qty_tp": "0",
        "pric_tp": "0",
        "trde_prica_tp": "0",
        "mrkt_open_tp": "0",
        "stex_tp": "3",            # 거래소: 3=통합
    }
    
    result, _ = post_api(
        host,
        "/api/dostk/rkinfo",
        api_id="ka10030",
        token=token,
        body=body
    )
    
    return result
