"""전일대비등락률상위요청 (ka10027)
참조: /tr_docs/ka10027.md
URL: /api/dostk/rkinfo
메서드: POST
"""

from api.client import post_api


def fn_ka10027(host: str, token: str) -> dict:
    """
    상승률 상위 20개 종목 조회
    
    Args:
        host: API 호스트 URL
        token: 접근토큰
    
    Returns:
        {
            "result_list": [
                {
                    "stk_cd": "000660",
                    "stk_nm": "SK하이닉스",
                    "cur_prc": "142600",
                    "flu_rt": "+5.25",  # 등락률 (%)
                    ...
                },
                ...
            ],
            "return_code": 0
        }
    """
    body = {
        "mrkt_tp": "000",
        "sort_tp": "1",
        "trde_qty_cnd": "0000",
        "stk_cnd": "0",
        "crd_cnd": "0",
        "updown_incls": "1",
        "pric_cnd": "0",
        "trde_prica_cnd": "0",
        "stex_tp": "3",
    }
    
    result, _ = post_api(
        host,
        "/api/dostk/rkinfo",
        api_id="ka10027",
        token=token,
        body=body
    )
    
    return result
