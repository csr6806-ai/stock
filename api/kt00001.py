from utils import http_gate
from utils.session import get_token, get_trading_mode


def fn_kt00001(host: str, qry_tp: str = "3") -> dict:
    """예수금상세현황요청 TR(kt00001). qry_tp: 3=추정, 2=일반."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    url = f"{host}/api/dostk/acnt"
    headers = {
        "Content-Type": "application/json;charset=UTF-8",
        "authorization": f"Bearer {token}",
        "api-id": "kt00001",
    }
    data = {"qry_tp": qry_tp}

    response = http_gate.post(url, headers=headers, json=data, timeout=10)
    response.raise_for_status()
    return response.json()


def fetch_d2_deposit(host: str) -> int:
    """D+2 추정예수금(d2_entra, 원). 조회 실패 시 RuntimeError."""
    result = fn_kt00001(host, qry_tp="3")
    if result.get("return_code") not in (0, "0", None):
        raise RuntimeError(f"예수금 조회 실패: {result.get('return_msg', '알 수 없는 오류')}")
    raw = str(result.get("d2_entra") or "").replace(",", "").strip()
    if not raw:
        raise RuntimeError("예수금 응답에 d2_entra(D+2 추정예수금) 필드가 없습니다.")
    return int(raw)
