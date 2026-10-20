"""main.py 감독(supervisor) 프로세스 ↔ 봇 프로세스 사이 약속 (import 시 부작용 없는 상수만)."""

RESTART_EXIT_CODE = 75  # 봇 프로세스가 이 코드로 끝나면 감독 프로세스가 다시 띄운다
SUPERVISED_ENV = "AISTOCK_SUPERVISED"  # 감독 프로세스가 띄운 봇 프로세스에만 "1"
