"""cond — 사용자 조건검색식 목록 조회."""

from __future__ import annotations

from api.ka10171 import fn_ka10171, parse_condition_entries
from utils import session

_TELEGRAM_MAX = 4096
_MAX_LINES = 150
_BODY_BUDGET = 3800


def _return_code_ok(code) -> bool:
    if code is None:
        return False
    return str(code) in ("0", "0.0")


def handle_cond() -> str:
    if not session.get_token() or not session.get_host_url():
        return "로그인이 필요합니다."

    try:
        result = fn_ka10171()
    except Exception as exc:
        return f"조건식 목록 조회 중 오류가 발생했습니다: {exc}"

    if not _return_code_ok(result.get("return_code")):
        msg = result.get("return_msg") or "알 수 없는 오류"
        return f"조건식 목록 조회 실패: {msg}"

    entries = parse_condition_entries(result)
    if not entries:
        return "저장된 조건검색식이 없습니다."

    total = len(entries)
    shown = entries[:_MAX_LINES]

    lines = ["====================", "[1] 내 조건검색식 목록", "====================", ""]
    for _, name in shown:
        lines.append(name)

    omitted = total - len(shown)
    if omitted > 0:
        lines.append("")
        lines.append(f"(상위 {len(shown)}개만 표시, 외 {omitted}개 생략)")

    text = "\n".join(lines)
    if len(text) > _TELEGRAM_MAX:
        text = text[:_BODY_BUDGET].rstrip() + "\n\n(메시지 길이 제한으로 일부 생략)"
    return text
