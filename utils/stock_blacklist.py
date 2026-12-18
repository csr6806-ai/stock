"""종목 블랙리스트 — 매매·종목코드 기반 기능 제외."""

from __future__ import annotations

from pathlib import Path

from utils.file_io import load_json, save_json
from utils.formatters import normalize_stk_cd  # noqa: F401 — utils.stock_blacklist 경로로 import 하는 모듈 유지

_DATA_DIR = Path(__file__).resolve().parent.parent / "config" / "data"
_BLACKLIST_FILE = _DATA_DIR / "stock_blacklist.json"


def _load() -> dict:
    data = load_json(_BLACKLIST_FILE, {"codes": []})
    codes = data.get("codes") if isinstance(data, dict) else None
    if not isinstance(codes, list):
        return {"codes": []}
    return {"codes": [normalize_stk_cd(c) for c in codes if str(c).strip()]}


def _save(data: dict) -> None:
    save_json(_BLACKLIST_FILE, data)


def list_codes() -> list[str]:
    return list(_load()["codes"])


def is_blacklisted(stk_cd: str) -> bool:
    code = normalize_stk_cd(stk_cd)
    if not code:
        return False
    return code in set(list_codes())


def is_weight_excluded(stk_cd: str) -> bool:
    """주식 비중·섹터 리스크 집계에서 제외할지.

    블랙리스트(거래정지 auto purge 등) 또는 종목정보 감리구분이 거래정지면 True.
    동결 잔고가 신규 매수 여력·섹터 한도를 잠그지 않게 한다.
    """
    code = normalize_stk_cd(stk_cd)
    if not code:
        return False
    if is_blacklisted(code):
        return True
    try:
        from utils.stock_lookup import lookup_stock_meta

        audit = str(lookup_stock_meta(code).get("audit") or "")
    except Exception:
        return False
    return "거래정지" in audit


def trade_block_reason(stk_cd: str) -> str | None:
    code = normalize_stk_cd(stk_cd)
    if not code or not is_blacklisted(code):
        return None
    return (
        f"{code} 종목은 블랙리스트에 등록되어 "
        "매수·매도 및 종목 관련 기능을 사용할 수 없습니다."
    )


def add_code(stk_cd_raw: str) -> tuple[bool, str]:
    from utils.stock_lookup import resolve_stk_cd_query

    code, err = resolve_stk_cd_query(stk_cd_raw)
    if err:
        return False, err
    if not code or len(code) != 6 or not code.isdigit():
        return False, "종목 코드 6자리를 입력해 주세요. (예: blacklist add 005930)"

    data = _load()
    codes: list[str] = data["codes"]
    if code in codes:
        return False, f"이미 블랙리스트에 있습니다: {code}"

    codes.append(code)
    _save({"codes": codes})
    return True, f"블랙리스트에 추가했습니다: {code}"


def remove_by_display_no(display_no: int) -> tuple[bool, str]:
    data = _load()
    codes: list[str] = data["codes"]
    index = display_no - 1
    if index < 0 or index >= len(codes):
        return False, f"1~{len(codes)} 사이의 번호를 입력해 주세요."

    removed = codes.pop(index)
    _save({"codes": codes})
    return True, f"블랙리스트에서 삭제했습니다: {removed}"


def remove_by_code(stk_cd_raw: str) -> tuple[bool, str]:
    code = normalize_stk_cd(stk_cd_raw)
    if not code or len(code) != 6 or not code.isdigit():
        return False, "종목 코드 6자리를 입력해 주세요."

    data = _load()
    codes: list[str] = data["codes"]
    if code not in codes:
        return False, f"블랙리스트에 없습니다: {code}"

    codes.remove(code)
    _save({"codes": codes})
    return True, f"블랙리스트에서 삭제했습니다: {code}"


def _name_matches(query: str, stk_nm: str) -> bool:
    q = query.strip().replace(" ", "").lower()
    nm = stk_nm.strip().replace(" ", "").lower()
    if not q or not nm:
        return False
    return q == nm or q in nm or nm in q


def _codes_matching_name(name_query: str) -> tuple[list[str], str | None]:
    """블랙리스트 종목 중 종목명이 query와 맞는 코드 목록."""
    from api.ka10001 import fn_ka10001
    from utils import session

    host = session.get_host_url()
    if not host or not session.get_token():
        return [], "로그인 후 종목명으로 삭제할 수 있습니다."

    codes = list_codes()
    if not codes:
        return [], "블랙리스트가 비어 있습니다."

    matched: list[str] = []
    for code in codes:
        try:
            result = fn_ka10001(host, code)
        except Exception:
            continue
        if result.get("return_code") not in (0, "0", None):
            continue
        stk_nm = str(result.get("stk_nm") or "").strip()
        if _name_matches(name_query, stk_nm):
            matched.append(code)

    return matched, None


def remove_by_reference(raw: str) -> tuple[bool, str]:
    """
    blacklist remove 인자: 목록 번호(1~N) · 6자리 종목코드 · 종목명.
    """
    token = str(raw or "").strip()
    if not token:
        return False, (
            "사용법: blacklist remove {번호|종목코드|종목명}\n"
            "  예: blacklist remove 1\n"
            "  예: blacklist remove 005930\n"
            "  예: blacklist remove 삼성전자"
        )

    codes = list_codes()
    if not codes:
        return False, "블랙리스트가 비어 있습니다."

    if token.isdigit() and len(token) <= 4:
        display_no = int(token)
        if 1 <= display_no <= len(codes):
            return remove_by_display_no(display_no)

    from utils.stock_lookup import resolve_stk_cd_query

    code, err = resolve_stk_cd_query(token)
    if err:
        return False, err
    return remove_by_code(code)


def format_list() -> str:
    codes = list_codes()
    lines = ["=== 종목 블랙리스트 ==="]
    if not codes:
        lines.append("(등록된 종목 없음)")
        return "\n".join(lines)

    for idx, code in enumerate(codes, start=1):
        lines.append(f"  {idx}. {code}")
    return "\n".join(lines)
