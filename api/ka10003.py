"""체결정보요청 (ka10003) — 최근 체결 틱과 체결강도.
참조: /tr_docs/ka10003.md
"""

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka10003(host: str, stk_cd: str, cont_yn: str = "N", next_key: str = "") -> dict:
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    body, _ = post_api(
        host,
        "/api/dostk/stkinfo",
        api_id="ka10003",
        token=token,
        body={"stk_cd": stk_cd},
        cont_yn=cont_yn,
        next_key=next_key,
    )
    return body


def _rate(raw) -> float | None:
    text = str(raw or "").replace(",", "").strip()
    if not text:
        return None
    try:
        return abs(float(text))
    except ValueError:
        return None


def fetch_trade_strength(host: str, stk_cd: str, samples: int = 3) -> list[float]:
    """최근 체결 틱의 체결강도(%) 최신순 최대 samples 개. 필드가 비면 빈 목록, 조회 실패는 RuntimeError."""
    body = fn_ka10003(host, stk_cd)
    if body.get("return_code") not in (0, "0", None):
        raise RuntimeError(body.get("return_msg") or "ka10003 조회 실패")
    rows = sorted(body.get("cntr_infr") or [], key=lambda r: str(r.get("tm", "")), reverse=True)
    values = [v for v in (_rate(r.get("cntr_str")) for r in rows) if v is not None and v > 0]
    return values[:samples]
