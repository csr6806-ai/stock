"""조건검색 요청 일반 TR(ka10172) — WebSocket CNSRREQ(search_type=0). /tr_docs/ka10172.md"""

from __future__ import annotations

import time
from typing import Any

from api.ka10171 import fn_ka10171
from realtime.condition_search_stream import extract_code_from_cnsr_row, normalize_stk_cd
from realtime.dostk_websocket import request_after_login
from utils.session import get_socket_url, get_token
from utils.settings import get_jggs_stex_tp

_PAGE_SLEEP_SEC = 0.3
_MAX_PAGES = 20


def fn_ka10172(
    cond_seq: str,
    *,
    stex_tp: str | None = None,
    cont_yn: str = "N",
    next_key: str = "",
) -> dict[str, Any]:
    token = get_token()
    socket_base = get_socket_url()
    if not token or not socket_base:
        raise RuntimeError("로그인이 필요합니다.")

    seq = str(cond_seq)
    return request_after_login(
        socket_base,
        token,
        {
            "trnm": "CNSRREQ",
            "seq": seq,
            "search_type": "0",
            "stex_tp": (stex_tp or get_jggs_stex_tp()).upper(),
            "cont_yn": cont_yn,
            "next_key": next_key,
        },
        expect_trnm="CNSRREQ",
        match=lambda resp: "return_code" in resp and str(resp.get("seq", seq)).strip() == seq,
    )


def fetch_condition_stocks(cond_seq: str) -> list[tuple[str, str]]:
    """조건식 검색 결과 [(6자리 코드, 종목명)]. 조건검색은 ka10171(목록조회)이 선행돼야 한다."""
    fn_ka10171()
    time.sleep(_PAGE_SLEEP_SEC)

    results: list[tuple[str, str]] = []
    seen: set[str] = set()
    cont_yn = "N"
    next_key = ""
    for _ in range(_MAX_PAGES):
        resp = fn_ka10172(cond_seq, cont_yn=cont_yn, next_key=next_key)
        if str(resp.get("return_code")) not in ("0", "0.0"):
            raise RuntimeError(resp.get("return_msg") or "조건검색 요청 실패")
        for row in resp.get("data") or []:
            raw = extract_code_from_cnsr_row(row)
            if not raw:
                continue
            code = normalize_stk_cd(raw)
            if code in seen:
                continue
            seen.add(code)
            name = str(row.get("302") or "").strip() if isinstance(row, dict) else ""
            results.append((code, name))
        if str(resp.get("cont_yn", "N")).upper() != "Y":
            break
        cont_yn = "Y"
        next_key = str(resp.get("next_key") or "")
        time.sleep(_PAGE_SLEEP_SEC)
    return results
