"""잔고(kt00004) 행 무결성 검증 (Hard Lock) — 종목명·현재가를 시세(ka10001)와 교차 확인.

잔고 응답의 종목코드·이름·현재가가 서로 밀리거나 다른 종목과 섞이면 엉뚱한 종목을 매도할 수 있으므로,
매도 진단 전에 한 번 대조해 불일치·검증 불가면 사유 문자열을 돌려준다 (호출 측은 해당 종목 진단을 보류).
기준 가격 = 시세 현재가 (없으면 기준가 = 전일 종가). 차이가 PRICE_TOLERANCE_PCT 이상이면 오류.
"""

from __future__ import annotations

import re

from api.ka10001 import fn_ka10001

PRICE_TOLERANCE_PCT = 10.0


def _norm_name(name: str) -> str:
    return re.sub(r"\s+", "", str(name or ""))


def _abs_int(raw) -> int:
    text = str(raw or "").replace(",", "").strip().lstrip("+-")
    try:
        return int(float(text)) if text else 0
    except ValueError:
        return 0


def verify_holding(host: str, code: str, name: str, price: int) -> str | None:
    """정상이면 None, 불일치·검증 불가면 사유."""
    try:
        info = fn_ka10001(host, code)
    except Exception as exc:
        return f"시세(ka10001) 조회 실패로 검증 불가: {exc}"
    if info.get("return_code") not in (0, "0", None):
        return f"시세(ka10001) 조회 실패로 검증 불가: {info.get('return_msg', '알 수 없는 오류')}"

    market_name = str(info.get("stk_nm") or "").strip()
    if name and market_name and _norm_name(name) != _norm_name(market_name):
        return f"잔고 종목명('{name}')과 시세 종목명('{market_name}') 불일치"

    reference, ref_label = _abs_int(info.get("cur_prc")), "실제 시장가"
    if reference <= 0:
        reference, ref_label = _abs_int(info.get("base_pric")), "전일 종가"
    if reference <= 0:
        return "시세 현재가·전일 종가가 없어 검증 불가"
    if price <= 0:
        return "잔고 현재가가 0"
    gap = (price / reference - 1) * 100
    if abs(gap) >= PRICE_TOLERANCE_PCT:
        return f"잔고 현재가({price:,}원)와 {ref_label}({reference:,}원) 불일치 ({gap:+.1f}%, 허용 ±{PRICE_TOLERANCE_PCT:g}%)"
    return None
