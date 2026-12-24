"""매수 후보 평일 자동 실행 스케줄러 — nextday_pick.time(기본 21:00, 장 마감 후)에 내일의 매수 후보 하루 1회,
nextday_pick.morning_time(기본 09:30)에 오전 매수 후보(그 시점 시세로 새로 선정) 하루 1회."""

from __future__ import annotations

import threading
from datetime import datetime

from telegram.tel_send import send_message
from utils.schedule_status import record_scheduler_heartbeat, run_recorded_job
from utils.settings import get_nextday_pick

_stop_event = threading.Event()
_thread: threading.Thread | None = None
_last_night_key = ""
_last_morning_key = ""


def _loop() -> None:
    global _last_night_key, _last_morning_key
    print("내일의 매수 후보 스케줄러 시작", flush=True)
    while not _stop_event.is_set():
        record_scheduler_heartbeat("nextday")
        now = datetime.now()
        try:
            cfg = get_nextday_pick()
        except Exception as exc:
            print(f"[pick] 설정 읽기 실패: {exc}", flush=True)
            cfg = {"enabled": False, "morning_enabled": False}
        today = now.strftime("%Y-%m-%d")
        hhmm = now.strftime("%H:%M")
        night_key = f"{today} {cfg['time']}"
        if (
            cfg["enabled"]
            and now.weekday() < 5
            and hhmm == cfg["time"]
            and _last_night_key != night_key
        ):
            _last_night_key = night_key
            from telegram.commands.pick_cmd import execute_pick
            from utils.condition_names import condition_label

            send_message(
                f"[pick 자동 실행 {cfg['time']}] {condition_label(cfg['cond_seq'])} 내일의 매수 후보 분석을 시작합니다."
            )
            threading.Thread(
                target=run_recorded_job,
                args=("pick", execute_pick, cfg["cond_seq"], cfg["top_n"]),
                kwargs={"scheduler": "nextday", "slot": str(cfg["time"]), "scheduled": True},
                name="pick-scheduled",
                daemon=True,
            ).start()
        morning_key = f"{today} {cfg['morning_time']}"
        if (
            cfg["morning_enabled"]
            and now.weekday() < 5
            and hhmm == cfg["morning_time"]
            and _last_morning_key != morning_key
        ):
            _last_morning_key = morning_key
            from telegram.commands.pick_cmd import execute_morning

            from utils.condition_names import condition_label

            send_message(
                f"[오전 매수 후보 {cfg['morning_time']}] {condition_label(cfg['cond_seq'])} 종목을 지금 시세 기준으로 새로 채점합니다."
            )
            threading.Thread(
                target=run_recorded_job,
                args=("morning", execute_morning),
                kwargs={"scheduler": "nextday", "slot": str(cfg["morning_time"]), "scheduled": True},
                name="morning-scheduled",
                daemon=True,
            ).start()
        if _stop_event.wait(timeout=max(60 - now.second, 1)):
            break


def start_nextday_scheduler() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop_event.clear()
    _thread = threading.Thread(target=_loop, name="nextday-pick", daemon=True)
    _thread.start()


def stop_nextday_scheduler() -> None:
    _stop_event.set()
