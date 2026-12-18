"""프로그램 종료(Ctrl+C · power off) · 재기동(restart) 시 정리·텔레그램 알림."""

from __future__ import annotations

import os

from telegram.tel_send import flush_outbound, send_message
from utils import session
from utils.process_control import RESTART_EXIT_CODE, SUPERVISED_ENV

_MODE_LABEL = {"paper": "모의투자", "real": "실제투자"}


def _stop_background_tasks() -> None:
    try:
        from trading.holdings_watch import stop_holdings_watch

        stop_holdings_watch()
    except Exception:
        pass
    try:
        from telegram.reservation_scheduler import stop_scheduler

        stop_scheduler()
    except Exception:
        pass
    try:
        from telegram.nextday_scheduler import stop_nextday_scheduler

        stop_nextday_scheduler()
    except Exception:
        pass
    try:
        from telegram.login_renewal import stop_scheduler as stop_login_renewal

        stop_login_renewal()
    except Exception:
        pass
    try:
        from telegram.exit_scheduler import stop_exit_scheduler

        stop_exit_scheduler()
    except Exception:
        pass
    try:
        from utils.dev_autoreload import stop_dev_autoreload

        stop_dev_autoreload()
    except Exception:
        pass


def _shutdown(headline: str) -> None:
    """백그라운드 작업 정지 → 키움 세션 로그아웃 → 텔레그램 알림(전송 완료까지 대기)."""
    was_logged_in = session.is_logged_in()
    mode = session.get_trading_mode()
    mode_label = _MODE_LABEL.get(mode or "", mode or "알 수 없음")

    _stop_background_tasks()

    if was_logged_in:
        session.clear_session()

    lines = [headline]
    if was_logged_in:
        lines.append(
            f"키움 REST 세션이 로그아웃(토큰 해제)되었습니다. ({mode_label})"
        )
    else:
        lines.append("키움 로그인 세션은 활성 상태가 아니었습니다.")

    try:
        send_message("\n".join(lines), block=True)
    except Exception as exc:
        print(f"[shutdown] 텔레그램 종료 알림 전송 실패: {exc}", flush=True)
    else:
        flush_outbound(timeout=10.0)


def notify_ctrl_c_shutdown() -> None:
    _shutdown("프로그램이 종료되었습니다. (Ctrl+C)")


def power_off() -> None:
    """명령 워커 스레드에서도 프로세스 전체를 끝낸다 (sys.exit 는 스레드만 끝나므로 os._exit).

    Oracle systemd(ai-stock) · autodeploy(30초)가 다시 띄울 수 있다.
    클라우드를 완전히 끄고 로컬로 전환하려면 `halt` 를 사용한다.
    """
    print("프로그램 종료 명령 수신", flush=True)
    _shutdown(
        "프로그램이 종료되었습니다. (power off)\n"
        "참고: Oracle에서는 systemd/autodeploy가 다시 기동할 수 있습니다. "
        "완전 정지는 halt 명령을 사용하세요."
    )
    os._exit(0)


def restart_program(*, reason: str = "manual", detail: str = "") -> str:
    """정리 후 RESTART_EXIT_CODE 로 종료 → main.py 감독 프로세스가 새 코드로 다시 띄운다.
    감독 없이 실행 중이면 재기동할 수 없으므로 안내 문구만 돌려준다."""
    if os.environ.get(SUPERVISED_ENV) != "1":
        return "재기동 불가: main.py 로 실행한 경우에만 restart 를 지원합니다. (power off 후 직접 다시 실행해 주세요)"
    if reason == "autoreload":
        print("소스 변경 자동 재기동", flush=True)
        extra = f"\n* 변경: {detail}" if detail else ""
        send_message(
            "소스 코드 변경이 감지되어 재기동합니다. (autoreload)\n"
            "진행 중인 분석·승인 대기 매도는 취소되고, 자동 손절 감시는 재기동 후 자동 재개됩니다."
            + extra,
            block=True,
        )
        _shutdown("프로그램이 종료되었습니다. (autoreload → 재기동 중)")
    else:
        print("재기동 명령 수신", flush=True)
        send_message(
            "프로그램을 종료 후 재기동합니다. (약 10~20초)\n"
            "진행 중인 분석·승인 대기 매도는 취소되고, 자동 손절 감시는 재기동 후 자동 재개됩니다.",
            block=True,
        )
        _shutdown("프로그램이 종료되었습니다. (restart → 재기동 중)")
    os._exit(RESTART_EXIT_CODE)
    return ""
