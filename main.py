"""프로그램 시작점.

감독(supervisor) 프로세스가 봇을 자식 프로세스로 실행하고, 봇이 RESTART_EXIT_CODE 로 끝나면
(텔레그램 restart 명령) 새 코드로 다시 띄운다. 그 외 종료 코드면 감독도 같은 코드로 끝난다.
봇 모듈은 import 만으로 스케줄러 스레드가 시작되므로 감독 프로세스에서는 import 하지 않는다.
"""

import os
import signal
import subprocess
import sys

from utils.process_control import RESTART_EXIT_CODE, SUPERVISED_ENV


def run_bot() -> None:
    from telegram.app_shutdown import notify_ctrl_c_shutdown
    from telegram.listener import listen_and_process

    try:
        listen_and_process()
    except KeyboardInterrupt:
        print("\n종료 처리 중... (로그아웃·텔레그램 알림, 강제 종료: Ctrl+C 한 번 더)", flush=True)
        try:
            notify_ctrl_c_shutdown()
        except KeyboardInterrupt:
            print("\n강제 종료합니다.", flush=True)
            os._exit(130)
        print("종료합니다.")


def supervise() -> int:
    # Ctrl+C 는 같은 콘솔의 봇 프로세스에도 전달된다. 감독은 무시하고 봇의 종료 처리가 끝날 때까지 기다린다.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    env = {**os.environ, SUPERVISED_ENV: "1"}
    cmd = [sys.executable, os.path.abspath(__file__), *sys.argv[1:]]
    while True:
        # 기동·재기동 직전 origin/main 을 ff-only 로 맞춤 (실패해도 로컬 코드로 계속).
        try:
            from utils.git_sync import print_startup_pull

            print_startup_pull()
        except Exception as exc:  # noqa: BLE001 — 감독 루프는 pull 실패로 중단하지 않음
            print(f"[startup-pull] 예외 — 로컬 코드로 기동 계속 ({exc})", flush=True)
        code = subprocess.Popen(cmd, env=env).wait()
        if code != RESTART_EXIT_CODE:
            return code
        print("\n[supervisor] 재기동 요청(종료 코드 75) → 프로그램을 다시 시작합니다...\n", flush=True)


if __name__ == "__main__":
    if os.environ.get(SUPERVISED_ENV) == "1":
        run_bot()
    else:
        sys.exit(supervise())