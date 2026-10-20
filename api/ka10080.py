"""주식분봉차트조회요청 (ka10080, OpenAPI+ opt10080 대응)
참조: /tr_docs/ka10080.md
"""

from datetime import datetime

from api.client import post_api
from utils.session import get_token, get_trading_mode


def _parse_close_price(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        cleaned = str(value).replace(",", "").lstrip("+-").strip()
        return float(cleaned)
    except ValueError:
        return None


def fn_ka10080(
    host: str,
    stk_cd: str,
    *,
    tic_scope: str = "1",
    upd_stkpc_tp: str = "1",
    base_dt: str = "",
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    body: dict = {
        "stk_cd": stk_cd,
        "tic_scope": tic_scope,
        "upd_stkpc_tp": upd_stkpc_tp,
    }
    if base_dt:
        body["base_dt"] = base_dt
    elif tic_scope != "1":
        body["base_dt"] = datetime.now().strftime("%Y%m%d")

    return post_api(
        host,
        "/api/dostk/chart",
        api_id="ka10080",
        token=token,
        body=body,
        cont_yn=cont_yn,
        next_key=next_key,
    )


def fetch_today_minutes(host: str, stk_cd: str, max_pages: int = 3) -> list[dict]:
    """오늘 1분봉 [{tm(HHmmss), open, high, low, close, volume}] 과거→최신. 오늘 봉이 없으면 빈 목록."""
    today = datetime.now().strftime("%Y%m%d")
    rows: list[dict] = []
    cont_yn, next_key = "N", ""
    for _ in range(max_pages):
        body, headers = fn_ka10080(host, stk_cd, tic_scope="1", cont_yn=cont_yn, next_key=next_key)
        if body.get("return_code") not in (0, "0", None):
            raise RuntimeError(body.get("return_msg", "분봉 조회 실패"))
        batch = body.get("stk_min_pole_chart_qry") or []
        rows.extend(batch)
        reached_past = any(not str(r.get("cntr_tm", "")).startswith(today) for r in batch)
        if reached_past or headers.get("cont-yn") != "Y":
            break
        cont_yn, next_key = "Y", headers.get("next-key", "")

    out = []
    for r in rows:
        tm = str(r.get("cntr_tm", ""))
        if not tm.startswith(today):
            continue
        close = _parse_close_price(r.get("cur_prc"))
        if close is None:
            continue
        out.append({
            "tm": tm[8:14],
            "open": _parse_close_price(r.get("open_pric")) or close,
            "high": _parse_close_price(r.get("high_pric")) or close,
            "low": _parse_close_price(r.get("low_pric")) or close,
            "close": close,
            "volume": _parse_close_price(r.get("trde_qty")) or 0.0,
        })
    out.sort(key=lambda x: x["tm"])
    return out


def fetch_minute_closes(host: str, stk_cd: str, min_bars: int) -> list[float]:
    """1분봉 종가 시계열(과거→최신)을 반환한다."""
    if min_bars < 2:
        min_bars = 2

    candles: list[dict] = []
    cont_yn = "N"
    next_key = ""
    last_return_code = None

    while True:
        body, headers = fn_ka10080(
            host,
            stk_cd,
            tic_scope="1",
            cont_yn=cont_yn,
            next_key=next_key,
        )
        last_return_code = body.get("return_code")
        if last_return_code not in (0, "0", None):
            raise RuntimeError(body.get("return_msg", "분봉 조회 실패"))

        batch = body.get("stk_min_pole_chart_qry") or []
        candles.extend(batch)

        if headers.get("cont-yn") != "Y" or len(candles) >= min_bars + 5:
            break

        cont_yn = "Y"
        next_key = headers.get("next-key", "")

    candles.sort(key=lambda row: row.get("cntr_tm", ""))
    closes: list[float] = []
    for row in candles:
        price = _parse_close_price(row.get("cur_prc"))
        if price is not None:
            closes.append(price)

    if len(closes) < min_bars:
        raise RuntimeError(
            f"분봉 데이터 부족 ({len(closes)}/{min_bars}): {stk_cd}"
        )

    return closes
