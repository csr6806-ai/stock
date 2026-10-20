from utils import http_gate


def fn_au10001(host: str, appkey: str, secretkey: str) -> dict:
    """접근토큰 발급 (TR: au10001)"""
    endpoint = "/oauth2/token"
    url = host + endpoint

    headers = {
        "Content-Type": "application/json;charset=UTF-8",
    }

    data = {
        "grant_type": "client_credentials",
        "appkey": appkey,
        "secretkey": secretkey,
    }

    response = http_gate.post(url, headers=headers, json=data, timeout=10)
    response.raise_for_status()
    return response.json()
