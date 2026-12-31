import time
from concurrent.futures import ThreadPoolExecutor

import requests

from config.config import telegram_chat_id, telegram_token
from telegram.commands.login import handle_login
from telegram.message_handler import handle_incoming_text
from telegram.terminal_log import log_incoming
from telegram.reservation_scheduler import start_scheduler
from telegram.tel_send import send_message


_cmd_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="telegram-cmd")


def get_message(update: dict) -> dict | None:
    """신규 메시지만 명령으로 처리한다.

    edited_message 는 무시한다. 승인(y) 대기 중 원문을 고치면 대기가
    '다른 입력'으로 취소·실패하는 오동작을 막기 위함.
    """
    return update.get("message")


def _telegram_get(url: str, *, params: dict | None = None, timeout: float) -> requests.Response:
    """Telegram long poll은 http_gate를 쓰지 않음 (단일 워커·4req/s와 충돌 방지)."""
    return requests.get(url, params=params, timeout=timeout)


def get_initial_offset(token: str) -> int | None:
    """실행 시점 이전의 메시지는 처리하지 않도록 offset을 설정한다."""
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    response = _telegram_get(url, timeout=10)
    response.raise_for_status()

    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "Telegram API 요청 실패"))

    updates = data.get("result", [])
    if not updates:
        return None

    return updates[-1]["update_id"] + 1


def _notify_llm_quota(text: str) -> None:
    from utils.gemini import QUOTA_ERROR_PREFIX

    send_message(
        "\n".join(
            [
                "====================",
                "[1] LLM 사용 한도 초과 (Google Gemini)",
                "====================",
                f"* {text.removeprefix(QUOTA_ERROR_PREFIX).strip()}",
                "> 그때까지 AI 응답(전문가 그룹 검토·뉴스 분석·자연어 명령)은 SKIP 하고 나머지 매매 기능은 그대로 동작합니다.",
            ]
        )
    )


def listen_and_process() -> None:
    if not telegram_token:
        raise SystemExit("config/config.py에 telegram_token 값을 설정해 주세요.")
    if not telegram_chat_id:
        raise SystemExit("config/config.py에 telegram_chat_id 값을 설정해 주세요.")

    # 프로그램 시작 알림
    print("프로그램 시작: 텔레그램으로 알림 전송 중...")
    send_message("프로그램이 시작되었습니다.")

    from utils.gemini import set_quota_notifier

    set_quota_notifier(_notify_llm_quota)

    # 모의투자 자동 로그인
    login_result = handle_login("paper")
    from utils import session

    session.debug_print_session()
    send_message(login_result)

    start_scheduler()

    from trading.holdings_watch import start_holdings_watch

    start_holdings_watch()

    from trading.auto_stop import resume_auto_stops

    resumed = resume_auto_stops()
    if resumed:
        send_message(resumed)

    from trading.fractional_manager import manager as fractional

    restored = fractional.resume()
    if restored:
        send_message(restored)

    from telegram.nextday_scheduler import start_nextday_scheduler

    start_nextday_scheduler()

    from telegram.exit_scheduler import start_exit_scheduler

    start_exit_scheduler()

    from telegram.commands.changelog_cmd import record_on_startup

    record_on_startup()

    from utils.dev_autoreload import start_dev_autoreload

    start_dev_autoreload()

    try:
        from utils.supabase_sync import start_snapshot_sync_loop

        start_snapshot_sync_loop()
    except Exception:
        pass

    try:
        from utils.control_worker import start_control_loop

        start_control_loop()
    except Exception:
        pass

    url = f"https://api.telegram.org/bot{telegram_token}/getUpdates"
    offset = get_initial_offset(telegram_token)

    print("텔레그램 명령 수신 대기 중... (종료: Ctrl+C)")

    poll_timeout = 30
    # Telegram long poll: HTTP read timeout은 poll timeout보다 충분히 길게
    http_read_timeout = poll_timeout + 20

    while True:
        params: dict = {"timeout": poll_timeout}
        if offset is not None:
            params["offset"] = offset

        try:
            response = _telegram_get(
                url, params=params, timeout=http_read_timeout
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            print(
                "[listener] getUpdates 네트워크 지연/타임아웃, 재시도합니다 "
                f"({exc.__class__.__name__})",
                flush=True,
            )
            time.sleep(2)
            continue

        data = response.json()
        if not data.get("ok"):
            print(
                f"[listener] Telegram API 오류: "
                f"{data.get('description', '알 수 없음')}",
                flush=True,
            )
            time.sleep(2)
            continue

        for update in data.get("result", []):
            offset = update["update_id"] + 1

            message = get_message(update)
            if not message:
                continue

            if str(message["chat"]["id"]) != str(telegram_chat_id):
                continue

            if message.get("from", {}).get("is_bot"):
                continue

            text = message.get("text")
            if not text:
                continue

            log_incoming(text)
            _cmd_executor.submit(handle_incoming_text, text)

        time.sleep(0.1)
