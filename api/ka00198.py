"""실시간종목조회순위 (ka00198)
참조: /tr_docs/ka00198.md
URL: /api/dostk/stkinfo (⚠️ 다른 API와 다름!)
메서드: POST
"""

from api.client import post_api


def fn_ka00198(host: str, token: str, qry_tp: str = "4") -> dict:
    """
    실시간 종목 조회 순위 (인기검색)
    
    Args:
        host: API 호스트 URL
        token: 접근토큰
        qry_tp: 조회 기준
            1: 1분
            2: 10분
            3: 1시간
            4: 당일 누적 (기본값)
            5: 30초
    
    Returns:
        {
            "item_inq_rank": [  # ⚠️ result_list가 아님!
                {
                    "stk_cd": "005930",
                    "stk_nm": "삼성전자",
                    "bigd_rank": "1",
                    "base_comp_chgr": "+0.57",  # 기준가 대비 등락율
                    "past_curr_prc": "+70700",
                    ...
                },
                ...
            ],
            "return_code": 0
        }
    """
    body = {"qry_tp": qry_tp}
    
    result, _ = post_api(
        host,
        "/api/dostk/stkinfo",  # ⚠️ rkinfo가 아님!
        api_id="ka00198",
        token=token,
        body=body
    )
    
    return result
