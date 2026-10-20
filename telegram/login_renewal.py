import threading
import time
from datetime import datetime, timedelta

from telegram.tel_send import send_message
from telegram.commands.login import handle_login

# 기본 갱신 시간 문자열 HH:MM, 장 시작 9:00 기준 5분전 08:55
DEFAULT_RENEWAL_TIME = "08:55"

# 로그인 갱신 시간 (변경 가능)
renewal_time = DEFAULT_RENEWAL_TIME

# 갱신 모드 (실제투자 or 모의투자), 기본은 모의투자
renewal_mode = "paper"

# 스케줄러 스레드 종료를 위한 이벤트
stop_event = threading.Event()


def set_renewal_time(time_str: str) -> bool:
    global renewal_time
    try:
        valid_time = datetime.strptime(time_str, "%H:%M")
        renewal_time = time_str
        return True
    except ValueError:
        return False


def run_renewal_scheduler():
    print(f"로그인 토큰 갱신 스케줄러 시작 (설정 시간: {renewal_time})")
    while not stop_event.is_set():
        now = datetime.now()
        target_time = datetime.strptime(renewal_time, "%H:%M").replace(
            year=now.year, month=now.month, day=now.day
        )

        # 만약 target 시간이 이미 지났으면 다음 날로
        if target_time <= now:
            target_time += timedelta(days=1)

        wait_seconds = (target_time - now).total_seconds()
        print(f"다음 토큰 갱신까지 {int(wait_seconds)}초 대기 중...")
        
        # wait_seconds 초 대기
        if stop_event.wait(timeout=wait_seconds):
            break

        # 토큰 갱신 진행
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 로그인 토큰 갱신 시작")
        result = handle_login(renewal_mode)
        # 결과를 터미널과 텔레그램에 출력
        print(result)
        send_message(result)


def stop_scheduler():
    stop_event.set()


def reset_renewal_settings() -> None:
    """갱신 설정을 기본값으로 복원"""
    global renewal_time, renewal_mode
    renewal_time = DEFAULT_RENEWAL_TIME
    renewal_mode = "paper"
    print(f"[DEBUG] 갱신 설정 기본값 복원: 시간={renewal_time}, 모드={renewal_mode}")



# 스레드 실행 함수
scheduler_thread = threading.Thread(target=run_renewal_scheduler, daemon=True)
scheduler_thread.start()
