"""텔레그램 sendMessage / sendDocument (비동기 전송 큐)."""

from __future__ import annotations

import html
import queue
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import requests

from config.config import telegram_chat_id, telegram_token
from telegram.terminal_log import log_outgoing

_SEND_RETRIES = 3
_SEND_RETRY_SLEEP_SEC = 1.0
_TELEGRAM_CHUNK = 4000

_outbound: queue.Queue[object | None] | None = None
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()


def _split_message(text: str, limit: int = _TELEGRAM_CHUNK) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    rest = text
    while rest:
        if len(rest) <= limit:
            parts.append(rest)
            break
        cut = rest.rfind("\n\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    return parts


def _post_with_retry(url: str, *, timeout: float, **kwargs) -> requests.Response | None:
    last_error: requests.RequestException | None = None
    for attempt in range(1, _SEND_RETRIES + 1):
        try:
            return requests.post(url, timeout=timeout, **kwargs)
        except requests.RequestException as exc:
            last_error = exc
            print(
                f"[telegram] HTTP 실패 ({attempt}/{_SEND_RETRIES}): {exc}",
                flush=True,
            )
            if attempt < _SEND_RETRIES:
                time.sleep(_SEND_RETRY_SLEEP_SEC)
    if last_error is not None:
        print(f"[telegram] 전송 포기: {last_error}", flush=True)
    return None


def _html_to_plain(message: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", message))


def _send_message_now(
    message: str,
    chat_id: str,
    token: str,
    parse_mode: str | None = None,
) -> dict | None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": message}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    response = _post_with_retry(url, timeout=15, json=payload)
    if parse_mode == "HTML" and response is not None and response.status_code == 400:
        print("[telegram] HTML 형식 거부 — 일반 텍스트로 재전송", flush=True)
        return _send_message_now(_html_to_plain(message), chat_id, token)
    if response is None:
        return None

    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        print(f"[telegram] sendMessage HTTP 오류: {exc}", flush=True)
        return None

    try:
        result = response.json()
    except ValueError as exc:
        print(f"[telegram] sendMessage JSON 오류: {exc}", flush=True)
        return None

    if not result.get("ok"):
        print(
            f"[telegram] sendMessage API 거부: "
            f"{result.get('description', '알 수 없음')}",
            flush=True,
        )
        return None

    return result


def _send_document_now(
    path: Path,
    caption: str,
    chat_id: str,
    token: str,
) -> dict | None:
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    data: dict = {"chat_id": chat_id}
    if caption:
        data["caption"] = caption

    response: requests.Response | None = None
    for attempt in range(1, _SEND_RETRIES + 1):
        try:
            with path.open("rb") as handle:
                response = requests.post(
                    url,
                    data=data,
                    files={"document": (path.name, handle, "text/csv")},
                    timeout=60,
                )
            break
        except requests.RequestException as exc:
            print(
                f"[telegram] sendDocument HTTP 실패 ({attempt}/{_SEND_RETRIES}): {exc}",
                flush=True,
            )
            if attempt < _SEND_RETRIES:
                time.sleep(_SEND_RETRY_SLEEP_SEC)
    if response is None:
        print("[telegram] 파일 전송 포기", flush=True)
        return None

    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        print(f"[telegram] sendDocument HTTP 오류: {exc}", flush=True)
        return None

    try:
        result = response.json()
    except ValueError as exc:
        print(f"[telegram] sendDocument JSON 오류: {exc}", flush=True)
        return None

    if not result.get("ok"):
        print(
            f"[telegram] sendDocument API 거부: "
            f"{result.get('description', '알 수 없음')}",
            flush=True,
        )
        return None

    return result


@dataclass(frozen=True)
class _TextJob:
    kind: Literal["text"]
    text: str
    chat_id: str
    token: str
    parse_mode: str | None = None


@dataclass(frozen=True)
class _DocumentJob:
    kind: Literal["document"]
    path: Path
    caption: str
    chat_id: str
    token: str


def _worker_loop() -> None:
    assert _outbound is not None
    while True:
        job = _outbound.get()
        try:
            if job is None:
                return
            if isinstance(job, _TextJob):
                _send_message_now(job.text, job.chat_id, job.token, job.parse_mode)
            elif isinstance(job, _DocumentJob):
                _send_document_now(job.path, job.caption, job.chat_id, job.token)
        finally:
            _outbound.task_done()


def _ensure_worker() -> queue.Queue[object | None]:
    global _outbound, _worker
    with _worker_lock:
        if _outbound is None:
            _outbound = queue.Queue()
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(
                target=_worker_loop,
                name="telegram-outbound",
                daemon=True,
            )
            _worker.start()
        return _outbound


def _enqueue_text(message: str, chat_id: str, token: str, parse_mode: str | None = None) -> None:
    q = _ensure_worker()
    for chunk in _split_message(message):
        q.put(_TextJob("text", chunk, chat_id, token, parse_mode))


def flush_outbound(timeout: float = 45.0) -> None:
    """큐에 쌓인 전송이 끝날 때까지 대기 (종료 알림 등)."""
    if _outbound is None:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _outbound.unfinished_tasks == 0:
            return
        time.sleep(0.05)


def send_message(
    message: str,
    chat_id: str | None = None,
    token: str | None = None,
    *,
    block: bool = False,
    parse_mode: str | None = None,
) -> dict | None:
    """텔레그램 sendMessage. 기본은 비동기(수신 루프 블로킹 없음).
    parse_mode="HTML" 이면 4000자 분할 시 태그가 깨지지 않도록 호출 측에서 짧게 나눠 보낼 것."""
    chat_id = chat_id or telegram_chat_id
    token = token or telegram_token

    if not token:
        raise ValueError("config/config.py에 telegram_token 값을 설정해 주세요.")
    if not chat_id:
        raise ValueError("config/config.py에 telegram_chat_id 값을 설정해 주세요.")

    try:
        from telegram.i18n_ko import localize_message

        message = localize_message(message)
    except Exception:
        pass
    plain = _html_to_plain(message) if parse_mode == "HTML" else message
    log_outgoing(plain)
    try:
        from utils.dashboard_events import record_dashboard_event

        record_dashboard_event(plain, source="telegram")
    except Exception:
        pass

    if block:
        last: dict | None = None
        for chunk in _split_message(message):
            last = _send_message_now(chunk, str(chat_id), token, parse_mode)
        return last

    _enqueue_text(message, str(chat_id), token, parse_mode)
    return None


def send_message_get_id(message: str) -> int | None:
    """즉시(블로킹) 전송하고 message_id 를 돌려준다 — 나중에 edit_message 로 바꿀 임시 메시지용. 실패 시 None."""
    if not telegram_token or not telegram_chat_id:
        raise ValueError("config/config.py에 telegram_token·telegram_chat_id 값을 설정해 주세요.")
    log_outgoing(message)
    try:
        from utils.dashboard_events import record_dashboard_event

        record_dashboard_event(message, source="telegram")
    except Exception:
        pass
    result = _send_message_now(_split_message(message)[0], str(telegram_chat_id), telegram_token)
    message_id = ((result or {}).get("result") or {}).get("message_id")
    return int(message_id) if message_id else None


def edit_message(message_id: int, message: str) -> bool:
    """editMessageText 로 기존 메시지를 바꾼다. 4000자를 넘으면 첫 조각만 수정하고 나머지는 새 메시지로 이어 보낸다.
    수정 실패 시 전체를 새 메시지로 보내고 False."""
    chunks = _split_message(message)
    url = f"https://api.telegram.org/bot{telegram_token}/editMessageText"
    payload = {"chat_id": str(telegram_chat_id), "message_id": message_id, "text": chunks[0]}
    response = _post_with_retry(url, timeout=15, json=payload)
    ok = False
    try:
        ok = bool(response is not None and response.json().get("ok"))
    except ValueError:
        ok = False
    if not ok:
        reason = response.text[:120] if response is not None else "응답 없음"
        print(f"[telegram] editMessageText 실패 — 새 메시지로 전송: {reason}", flush=True)
        send_message(message)
        return False
    log_outgoing(chunks[0])
    for chunk in chunks[1:]:
        send_message(chunk)
    return True


_HTML_BLOCK_CHARS = 3500


def send_html_blocks(blocks: list[str]) -> None:
    """각자 완결된 HTML 블록들을 태그가 잘리지 않게 메시지 단위로 묶어 순서대로 전송."""
    chunk: list[str] = []
    size = 0
    for block in blocks:
        if chunk and size + len(block) + 2 > _HTML_BLOCK_CHARS:
            send_message("\n\n".join(chunk), parse_mode="HTML")
            chunk, size = [], 0
        chunk.append(block)
        size += len(block) + 2
    if chunk:
        send_message("\n\n".join(chunk), parse_mode="HTML")


def send_document(
    file_path: str | Path,
    caption: str = "",
    chat_id: str | None = None,
    token: str | None = None,
    *,
    block: bool = False,
) -> dict | None:
    """CSV 등 파일 전송."""
    chat_id = chat_id or telegram_chat_id
    token = token or telegram_token

    if not token:
        raise ValueError("config/config.py에 telegram_token 값을 설정해 주세요.")
    if not chat_id:
        raise ValueError("config/config.py에 telegram_chat_id 값을 설정해 주세요.")

    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"파일을 찾을 수 없습니다: {path}")

    file_note = f"(파일) {path.name}"
    log_outgoing(f"{file_note}\n{caption}" if caption else file_note)

    if block:
        return _send_document_now(path, caption, str(chat_id), token)

    q = _ensure_worker()
    q.put(_DocumentJob("document", path, caption, str(chat_id), token))
    return None
