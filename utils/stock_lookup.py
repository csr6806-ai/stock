"""종목명 → 6자리 코드 (ka10099 리스트 캐시)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from utils.stock_blacklist import normalize_stk_cd

_CACHE_FILE = (
    Path(__file__).resolve().parent.parent / "config" / "data" / "stock_name_index.json"
)
_CACHE_TTL_SEC = 7 * 24 * 3600
_CACHE_VERSION = 2
_MARKETS = ("0", "10")  # 코스피, 코스닥


def sor_stk_cd(stk_cd: str) -> str:
    """KRX+NXT 통합(SOR) 조회용 종목코드 '196170_AL'. 키움 HTS 기본 화면과 같은 통합 기준."""
    return f"{normalize_stk_cd(stk_cd)}_AL"


def _name_matches(query: str, stk_nm: str) -> bool:
    q = query.strip().replace(" ", "").lower()
    nm = stk_nm.strip().replace(" ", "").lower()
    if not q or not nm:
        return False
    return q == nm or q in nm or nm in q


def _is_code_token(raw: str) -> bool:
    s = raw.strip()
    if not s.isdigit():
        return False
    code = normalize_stk_cd(s)
    return len(code) == 6 and code.isdigit()


def _load_cache() -> dict | None:
    if not _CACHE_FILE.is_file():
        return None
    try:
        with _CACHE_FILE.open(encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or "entries" not in data:
        return None
    if data.get("version") != _CACHE_VERSION:
        return None
    updated = float(data.get("updated_at", 0))
    if time.time() - updated > _CACHE_TTL_SEC:
        return None
    return data


def _save_cache(entries: list[dict]) -> None:
    _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": _CACHE_VERSION, "updated_at": time.time(), "entries": entries}
    with _CACHE_FILE.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _entries_from_pages(pages: list[dict], market: str = "") -> list[dict]:
    out: list[dict] = []
    for page in pages:
        for row in page.get("list") or []:
            if not isinstance(row, dict):
                continue
            code = normalize_stk_cd(str(row.get("code") or row.get("stk_cd") or ""))
            name = str(row.get("name") or row.get("stk_nm") or "").strip()
            if len(code) == 6 and name:
                out.append(
                    {
                        "code": code,
                        "name": name,
                        "market": market,
                        "audit": str(row.get("auditInfo") or "").strip(),
                        "warning": str(row.get("orderWarning") or "").strip(),
                        "sector": str(row.get("upName") or "").strip(),
                        "size": str(row.get("upSizeName") or "").strip(),
                    }
                )
    return out


def _refresh_index(host: str) -> list[dict]:
    from api.ka10099 import fn_ka10099_all

    entries: list[dict] = []
    seen: set[str] = set()
    for mrkt_tp in _MARKETS:
        for page in fn_ka10099_all(host, mrkt_tp):
            for item in _entries_from_pages([page], market=mrkt_tp):
                if item["code"] in seen:
                    continue
                seen.add(item["code"])
                entries.append(item)
    _save_cache(entries)
    return entries


def _get_index(host: str) -> list[dict]:
    cached = _load_cache()
    if cached:
        return list(cached.get("entries") or [])
    return _refresh_index(host)


def resolve_stk_cd_query(query: str, *, host: str | None = None) -> tuple[str | None, str | None]:
    """
    종목코드 6자리 또는 종목명 → 6자리 코드.
    Returns (code, error_message).
    """
    raw = str(query or "").strip()
    if not raw:
        return None, "종목 코드 또는 종목명을 입력해 주세요."

    if _is_code_token(raw):
        return normalize_stk_cd(raw), None

    from utils import session

    host_url = host or session.get_host_url()
    if not host_url or not session.get_token():
        return None, "종목명 조회는 로그인 후 사용할 수 있습니다."

    try:
        entries = _get_index(host_url)
    except Exception as exc:
        return None, f"종목 목록 조회 실패: {exc}"

    exact: list[str] = []
    partial: list[str] = []
    for item in entries:
        code = item.get("code", "")
        name = item.get("name", "")
        q = raw.replace(" ", "").lower()
        nm = name.replace(" ", "").lower()
        if q == nm:
            exact.append(code)
        elif _name_matches(raw, name):
            partial.append(code)

    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        return None, f"종목명 '{raw}'에 여러 종목이 있습니다: {', '.join(exact)}"

    if len(partial) == 1:
        return partial[0], None
    if len(partial) > 1:
        return (
            None,
            f"종목명 '{raw}'에 해당하는 종목이 여러 개입니다: {', '.join(partial[:8])}"
            + (" …" if len(partial) > 8 else "")
            + "\n종목코드 6자리로 입력해 주세요.",
        )

    return None, f"종목명 '{raw}'을(를) 찾지 못했습니다. 종목코드 6자리로 입력해 주세요."


def find_code_in_index(name: str) -> str | None:
    """로그인 없이 저장된 종목 목록(stock_name_index.json)에서 종목명 정확 일치 → 코드. 없거나 여럿이면 None."""
    q = str(name or "").replace(" ", "").lower()
    cached = _load_cache() or {}
    hits = [e.get("code", "") for e in cached.get("entries") or [] if str(e.get("name", "")).replace(" ", "").lower() == q]
    return hits[0] if len(hits) == 1 else None


_name_by_code: dict[str, str] = {}


def lookup_stock_name(stk_cd: str, *, host: str | None = None) -> str:
    """6자리 코드 → 종목명. 캐시 목록 우선, 없으면 ka10001. 실패 시 빈 문자열."""
    code = normalize_stk_cd(stk_cd)
    if not code:
        return ""
    if code in _name_by_code:
        return _name_by_code[code]

    from utils import session

    host_url = host or session.get_host_url()
    if not host_url or not session.get_token():
        cached = _load_cache() or {}
        return next((str(e.get("name") or "") for e in cached.get("entries") or [] if e.get("code") == code), "")

    try:
        for item in _get_index(host_url):
            c = item.get("code", "")
            if c and c not in _name_by_code:
                _name_by_code[c] = item.get("name", "")
    except Exception:
        pass
    if _name_by_code.get(code):
        return _name_by_code[code]

    try:
        from api.ka10001 import fn_ka10001

        info = fn_ka10001(host_url, code)
        name = str(info.get("stk_nm") or "").strip()
    except Exception:
        name = ""
    _name_by_code[code] = name
    return name


_meta_by_code: dict[str, dict] = {}


def lookup_stock_meta(stk_cd: str, *, host: str | None = None) -> dict:
    """
    ka10099 목록 기반 종목 메타. 없으면 빈 dict.
      market: "0" 코스피 / "10" 코스닥, audit: 감리구분(정상·관리종목·거래정지·투자경고 등),
      warning: 투자유의(0 해당없음, 2 정리매매, 3 단기과열, 4 투자위험, 5 투자경고),
      sector: 업종명, size: 대형주·중형주·소형주 (ETF·우선주는 빈값)
    """
    code = normalize_stk_cd(stk_cd)
    if not _meta_by_code:
        from utils import session

        host_url = host or session.get_host_url()
        if not host_url or not session.get_token():
            return {}
        try:
            for item in _get_index(host_url):
                if item.get("code"):
                    _meta_by_code[item["code"]] = item
        except Exception:
            return {}
    return dict(_meta_by_code.get(code) or {})


def format_stock_label(stk_cd: str, *, host: str | None = None) -> str:
    """'종목명(코드)' — 이름을 못 찾으면 코드만."""
    code = normalize_stk_cd(stk_cd) or str(stk_cd).strip()
    name = lookup_stock_name(code, host=host)
    return f"{name}({code})" if name else code


def resolve_stk_cd(raw: str, *, host: str | None = None) -> tuple[str, str | None]:
    """종목코드 또는 종목명 → (6자리 코드, 오류). resolve_stk_cd_query 와 동일."""
    return resolve_stk_cd_query(raw, host=host)


def resolve_command_stock(
    command: str,
    token_index: int,
    *,
    host: str | None = None,
) -> tuple[str, str | None]:
    """공백 분리 명령에서 token_index 위치 종목 인자를 코드로 치환."""
    parts = command.split()
    if token_index < 0 or token_index >= len(parts):
        return command, None
    code, err = resolve_stk_cd_query(parts[token_index], host=host)
    if err:
        return command, err
    parts[token_index] = code
    return " ".join(parts), None
