"""조건검색 요청 일반 TR(ka10172) — WebSocket CNSRREQ(search_type=0). /tr_docs/ka10172.md"""

from __future__ import annotations

import time
from typing import Any

from api.condition_catalog import normalize_cond_seq, refresh_condition_catalog
from api.ka10174 import fn_ka10174_clear
from realtime.condition_search_stream import extract_code_from_cnsr_row, normalize_stk_cd
from realtime.dostk_websocket import request_after_login
from utils.session import get_socket_url, get_token
from utils.settings import get_jggs_stex_tp

_PAGE_SLEEP_SEC = 0.3
_MAX_PAGES = 20


def _cnsrreq_match(seq: str):
    want = normalize_cond_seq(seq)

    def _ok(resp: dict[str, Any]) -> bool:
        if "return_code" not in resp:
            return False
        if str(resp.get("seq", want)).strip() != want:
            return False
        return True

    return _ok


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

    seq = normalize_cond_seq(cond_seq)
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
        match=_cnsrreq_match(seq),
    )


def fetch_condition_stocks(cond_seq: str) -> list[tuple[str, str]]:
    """조건식 검색 결과 [(6자리 코드, 종목명)]. CNSRLST 갱신 후 일반(0) 조회."""
    catalog = refresh_condition_catalog()
    seq = normalize_cond_seq(cond_seq)
    if catalog and seq not in catalog:
        sample = ", ".join(f"{k}" for k in sorted(catalog, key=lambda x: int(x) if x.isdigit() else 0)[:12])
        raise RuntimeError(
            f"조건식 {seq}번이 HTS 목록에 없습니다. `cond` 로 번호를 확인하세요. (등록: {sample}…)"
        )
    try:
        fn_ka10174_clear(seq)
    except Exception as exc:
        print(f"[ka10172] CNSRCLR {seq} (구독 해제 시도): {exc}", flush=True)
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


def fetch_condition_hits(
    cond_seqs: list[str],
    *,
    priority_fn=None,
) -> list[tuple[str, str, list[str]]]:
    """여러 조건식 합집합 + 종목별 출처 조건식 번호 목록.

    반환: [(코드, 종목명, [걸린 조건식번호…])]. 같은 종목이 여러 식에 걸리면 seq 를 모두 남긴다.
    개별 조건식 조회 실패는 경고만 남기고 나머지 조건식 수집을 계속한다.
    priority_fn(code, seqs) 가 있으면 출처 번호 목록만 재정렬한다. 전략 해석은 호출 측에 둔다.
    """
    by_code: dict[str, tuple[str, list[str]]] = {}
    order: list[str] = []
    for seq in cond_seqs:
        try:
            rows = fetch_condition_stocks(seq)
        except Exception as exc:
            print(f"[ka10172] 조건식 {seq} 조회 실패 — 나머지 조건식 계속: {exc}", flush=True)
            continue
        for code, name in rows:
            if code not in by_code:
                by_code[code] = (name, [seq])
                order.append(code)
                continue
            prev_name, seqs = by_code[code]
            if seq not in seqs:
                seqs.append(seq)
            if name and not prev_name:
                by_code[code] = (name, seqs)
    hits = []
    for code in order:
        name, seqs = by_code[code]
        if callable(priority_fn):
            try:
                ordered = priority_fn(code, list(seqs))
                if isinstance(ordered, list) and ordered:
                    seqs = [str(s) for s in ordered]
            except Exception as exc:
                print(f"[ka10172] 우선순위 정렬 생략 {code}: {exc}", flush=True)
        hits.append((code, name, seqs))
    return hits


def fetch_condition_stocks_multi(cond_seqs: list[str]) -> list[tuple[str, str]]:
    """여러 조건식 결과 종목 합집합 (종목코드 기준 중복 제거, 먼저 나온 조건 우선)."""
    return [(code, name) for code, name, _ in fetch_condition_hits(cond_seqs)]
