import threading
from datetime import datetime

from telegram.tel_send import send_message
from telegram.commands.login import handle_login
from utils.schedule_status import record_scheduler_heartbeat, run_recorded_job
from utils.settings import get_login_renewal, set_login_renewal

# 갱신 모드 (실제투자 or 모의투자), 기본은 모의투자
renewal_mode = "paper"

stop_event = threading.Event()
_scheduler_wakeup = threading.Event()
_thread: threading.Thread | None = None
_last_run_key = ""


def wake_scheduler() -> None:
    """설정 변경 시 대기 타이머를 다음 분 루프에서 즉시 재계산."""
    _scheduler_wakeup.set()


def set_renewal_time(time_str: str) -> bool:
    try:
        set_login_renewal(time=time_str)
    except ValueError:
        return False
    wake_scheduler()
    return True


def run_renewal_scheduler() -> None:
    global _last_run_key
    cfg = get_login_renewal()
    print(f"로그인 토큰 갱신 스케줄러 시작 (설정 시간: {cfg['time']})", flush=True)
    while not stop_event.is_set():
        record_scheduler_heartbeat("renewal")
        now = datetime.now()
        try:
            cfg = get_login_renewal()
        except Exception as exc:
            print(f"[login_renewal] 설정 읽기 실패: {exc}", flush=True)
            cfg = {"enabled": False, "time": "08:55"}
        today = now.strftime("%Y-%m-%d")
        hhmm = now.strftime("%H:%M")
        run_key = f"{today} {cfg['time']}"
        if cfg.get("enabled", True) and hhmm == cfg["time"] and _last_run_key != run_key:
            _last_run_key = run_key
            from utils.krx_calendar import krx_closed_reason

            closed = krx_closed_reason(now)
            if closed:
                msg = f"휴장일({closed})이라 토큰 갱신을 건너뜁니다."
                print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)
                send_message(msg)
                if _scheduler_wakeup.is_set():
                    _scheduler_wakeup.clear()
                if stop_event.wait(timeout=max(60 - now.second, 1)):
                    break
                continue
            print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] 로그인 토큰 갱신 시작", flush=True)

            def _renew() -> None:
                result = handle_login(renewal_mode)
                print(result, flush=True)
                send_message(result)

            run_recorded_job("renewal", _renew, scheduler="renewal", slot=str(cfg["time"]))
            # 한투: 키움과 동일 시각에 자동 갱신 (유효기간 1일 · kis.auto_renewal)
            try:
                from kis.kis_auth import format_renewal_message, login, resolve_renewal_mode
                from utils.settings import get_kis

                if get_kis().get("auto_renewal", True):
                    kis_mode = resolve_renewal_mode()
                    if kis_mode:
                        print(f"[login_renewal] 한투 토큰 갱신 ({kis_mode})", flush=True)
                        kis_result = login(kis_mode)
                        kis_msg = format_renewal_message(kis_result)
                        print(kis_msg, flush=True)
                        send_message(kis_msg)
            except Exception as exc:
                print(f"[login_renewal] 한투 갱신 실패: {exc}", flush=True)
                try:
                    from utils.ops_events import record_ops_event

                    record_ops_event("kis-renewal", str(exc), level="error")
                except Exception:
                    pass
                try:
                    from utils.public_ip import append_public_ip_to_message

                    send_message(append_public_ip_to_message(f"한투 토큰 자동 갱신 실패: {exc}"))
                except Exception:
                    send_message(f"한투 토큰 자동 갱신 실패: {exc}")
        if _scheduler_wakeup.is_set():
            _scheduler_wakeup.clear()
        if stop_event.wait(timeout=max(60 - now.second, 1)):
            break


def stop_scheduler() -> None:
    stop_event.set()
    wake_scheduler()


def reset_renewal_settings() -> None:
    """갱신 설정을 기본값으로 복원 (settings.json + 메모리 모드)."""
    global renewal_mode
    from utils.settings import DEFAULT_FILE, load_json, load_settings, save_settings

    defaults = load_json(DEFAULT_FILE).get("login_renewal", {"enabled": True, "time": "08:55"})
    settings = load_settings()
    settings["login_renewal"] = defaults
    save_settings(settings)
    renewal_mode = "paper"
    wake_scheduler()
    print(
        f"[DEBUG] 갱신 설정 기본값 복원: 시간={defaults.get('time')}, 모드={renewal_mode}",
        flush=True,
    )


def start_renewal_scheduler() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    stop_event.clear()
    _thread = threading.Thread(target=run_renewal_scheduler, name="login-renewal", daemon=True)
    _thread.start()


# 하위 호환: import 시 스케줄러 자동 시작
start_renewal_scheduler()