"""자연어 → 프로그램 명령 (Google Gemini) 및 실행 확인 대기."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from utils.gemini import post_gemini
from utils.google_ai_keys import configured_google_ai_api_keys

_GUIDE_PATH = Path(__file__).resolve().parent.parent / "command_guide.md"


def _post_gemini(body: dict) -> tuple[dict | None, str | None]:
    return post_gemini(body, log_tag="nl_command")

_pending_lock = threading.Lock()
_pending_commands: list[str] | None = None
_pending_original_text: str | None = None


def get_pending_commands() -> list[str] | None:
    with _pending_lock:
        if _pending_commands is None:
            return None
        return list(_pending_commands)


def get_pending_original_text() -> str | None:
    with _pending_lock:
        return _pending_original_text


def set_pending_commands(commands: list[str], original_text: str) -> None:
    with _pending_lock:
        global _pending_commands, _pending_original_text
        _pending_commands = list(commands)
        _pending_original_text = original_text.strip()


def clear_pending_commands() -> None:
    with _pending_lock:
        global _pending_commands, _pending_original_text
        _pending_commands = None
        _pending_original_text = None


def is_execute_confirmation(text: str) -> bool:
    from telegram.confirm_select import YES_INPUTS, normalize_confirm_text

    return normalize_confirm_text(text) in YES_INPUTS


def format_confirmation_prompt(commands: list[str], original_text: str) -> str:
    lines = ["다음 명령을 실행할까요?", ""]
    orig = original_text.strip()
    if len(commands) == 1 and orig:
        lines.append(f"1. {orig} ({commands[0]})")
    else:
        if orig:
            lines.append(f"요청: {orig}")
            lines.append("")
        for idx, cmd in enumerate(commands, start=1):
            lines.append(f"{idx}. {cmd}")
    lines.append("")
    if len(commands) > 1:
        lines.append("전체 실행: y·예·네 · 일부만 실행: 번호 입력 (예: 1 또는 1,3)")
    else:
        lines.append("실행하려면 y (또는 예·네·ㅛ) 를 입력하세요.")
    lines.append("취소: n · 같은 요청을 다시 보내면 대기 유지 · 그 외 새 명령은 대기 취소 후 처리")
    return "\n".join(lines)


def _load_command_guide() -> str:
    if not _GUIDE_PATH.is_file():
        raise FileNotFoundError(f"command_guide.md 없음: {_GUIDE_PATH}")
    return _GUIDE_PATH.read_text(encoding="utf-8")


def _build_prompt(user_text: str, guide: str) -> str:
    return f"""You convert user natural language (Korean or English) into exact one-line commands for the AI-Stock Telegram trading bot.

COMMAND REFERENCE (authoritative):
{guide}

OUTPUT RULES (strict):
- Respond with a JSON array of strings only. Example: ["buy 005930 max 100000","start stls"]
- Each array element is one complete command line (no embedded newlines).
- Use only commands documented in the reference. Do not invent syntax.
- If the request cannot be mapped to valid commands, return [].
- If multiple commands are required, return them in execution order (top to bottom).
- No explanations, markdown, or code fences — JSON array only.
- Prefer 6-digit stock codes when the user gives a ticker name you can resolve; if impossible, return [] rather than guessing wrong codes.

USER REQUEST:
{user_text.strip()}
"""


def _parse_commands_payload(raw: str) -> list[str]:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    data = json.loads(text)
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for item in data:
        line = str(item).strip()
        if line:
            out.append(line)
    return out


def natural_language_to_commands(user_text: str) -> tuple[list[str] | None, str | None]:
    """
    자연어를 명령 배열로 변환.
    Returns (commands, error_message). error_message가 있으면 commands는 None.
    """
    if not configured_google_ai_api_keys():
        return None, (
            "config/config.py에 google_ai_api_key 또는 google_ai_api_key_2를 "
            "설정해 주세요."
        )

    try:
        guide = _load_command_guide()
    except OSError as exc:
        return None, f"command_guide.md를 읽을 수 없습니다: {exc}"

    body = {
        "contents": [{"parts": [{"text": _build_prompt(user_text, guide)}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
            },
        },
    }

    payload, call_error = _post_gemini(body)
    if call_error:
        return None, call_error
    assert payload is not None

    try:
        candidates = payload.get("candidates") or []
        if not candidates:
            block = payload.get("promptFeedback") or {}
            return None, f"Google AI 응답 없음: {block or payload}"

        parts = candidates[0].get("content", {}).get("parts") or []
        if not parts:
            return None, "Google AI 응답 본문이 비어 있습니다."

        raw_text = parts[0].get("text", "")
        commands = _parse_commands_payload(raw_text)
        return commands, None
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        return None, f"Google AI 응답 파싱 실패: {exc}"
