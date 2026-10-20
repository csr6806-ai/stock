"""거래대금상위요청 (ka10032)
참조: /tr_docs/ka10032.md
URL: /api/dostk/rkinfo
메서드: POST
"""

from api.client import post_api


def fn_ka10032(host: str, token: str) -> dict:
    """
    거래대금 상위 20개 종목 조회
    
    Args:
        host: API 호스트 URL
        token: 접근토큰
    
    Returns:
        {
            "trde_prica_upper": [
                {
                    "stk_cd": "005930",
                    "stk_nm": "삼성전자",
                    "now_rank": "1",
                    "cur_prc": "70700",
                    "flu_rt": "+0.57",
                    "trde_prica": "5308092",
                    ...
                },
                ...
            ],
            "return_code": 0
        }
    """
    body = {
        "mrkt_tp": "000",        # 시장구분: 000=전체, 001=코스피, 101=코스닥
        "mang_stk_incls": "1",   # 관리종목포함: 0=미포함, 1=포함
        "stex_tp": "3",          # 거래소구분: 1=KRX, 2=NXT, 3=통합
    }
    
    result, _ = post_api(
        host,
        "/api/dostk/rkinfo",
        api_id="ka10032",
        token=token,
        body=body
    )
    
    return result
