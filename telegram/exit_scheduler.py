"""정기 매도 진단·추천 성과 갱신 스케줄러 (평일) + AI 시스템 점검 브리핑 (daily_briefing.weekends 면 주말 포함 매일).

  auto_sell.schedule(기본 09:15·10:30·13:30·14:50) : auto sell 진단 자동 실행 → 실전 confirm 이면 y/n 승인, 모의·auto 면 즉시 매도
                                                   event_driven.exit_on_sell_news 면 재료 일정 점검 포함
                                                   (재료 소멸 보유 종목 → 최소 1/3 비중 축소 승인 대기)
                                                   주말·공휴일·거래소 휴장일에는 건너뛴다
  auto_buy_schedule(기본 09:10~15:00 30분 간격)  : auto buy 최대예수금(budget=0) · cond 0,1,2,3,4 정기 실행 (거래일·로그인·장중). 진입 허용 전이면 허용 시각까지 대기
                                                   주말·공휴일·거래소 휴장일에는 건너뛴다
  recm_perf_time(기본 16:10)                      : recm_log.csv · review/signal_log.csv 의 5·10·20거래일 수익률(ret5/10/20) 채우기
  daily_briefing.time(기본 10:45)                 : AI 시스템 점검 브리핑·오류 시 auto_fix (telegram/daily_reviewer.py)
  watch_real_schedule.accounts                    : 타사 계좌 정기 점검 — mode=eval|anal (account_modes)
                                                   (기본 둘 다 anal · 삼증 08:15·16:00·18:00 · 한투 08:30·17:00·19:00·20:00)
  watch_real_log.eod_digest_time(기본 15:40)      : 당일 snapshots·pulse·advisor EOD 다이제스트 TG
  deferred_sells (장 개시 1회)                    : 장외 watch/auto sell 유예 → 잔고 재검증 후 y/n 승인 대기
  resume_monitors (장 개시 1회)                   : 야간 기동 시 생략한 자동청산·분할매매 감시 재개
  git_sync.time(기본 00:00, 주말 포함 매일)        : GitHub 자동 업로드 (utils/git_sync.py) — 변경 있을 때만 커밋·푸시·알림
  elevate_cycle(기본 OFF, interval 10분)           : 고도화 승인 사이클 — 제안 후 y 승인 시 Gemini 패치 (telegram/elevate_*.py)
매도 진단·성과 갱신은 로그인 세션이 없거나 장 시간(mkhr)이 아니면 그 회차는 건너뛴다.
타사 계좌 정기 점검은 장 시간 밖(조조·장후) 슬롯도 실행한다 — 로그인만 필요.
"""

from __future__ import annotations

import threading
from datetime import datetime

from telegram.tel_send import send_message
from utils.schedule_status import record_scheduler_heartbeat, run_recorded_job
from utils.settings import (
    get_auto_buy_schedule,
    get_auto_position_advisor,
    get_auto_sell_settings,
    get_daily_briefing,
    get_git_sync_time,
    get_recm_perf_time,
    get_watch_real_jobs,
    get_watch_real_log,
)

_stop_event = threading.Event()
_thread: threading.Thread | None = None
_done: set[str] = set()  # "YYYY-MM-DD HH:MM kind"


def _market_start_slot() -> str:
    try:
        from utils.settings import get_market_hours

        return str(get_market_hours()[0] or "09:00")
    except Exception:
        return "09:00"


def _logged_in_host() -> str | None:
    from utils import session

    host = session.get_host_url()
    return host if host and session.is_logged_in() else None


def _run_sell_diagnosis(hhmm: str) -> None:
    from telegram.commands.sell_cmd import handle_auto_sell
    from utils.market_hours import is_trading_session

    if not _logged_in_host() or not is_trading_session():
        print(f"[exit_scheduler] {hhmm} 정기 매도 진단 건너뜀 (로그인·장 시간·휴장)", flush=True)
        return "skipped"
    from utils.settings import get_event_driven

    cfg = get_event_driven()
    event_check = bool(cfg.get("enabled", True) and cfg.get("exit_on_sell_news", True))
    send_message(f"[정기 매도 진단 {hhmm}] 보유 종목 auto sell 진단을 시작합니다.")
    # 다른 분석(auto buy 등) 중이면 대기열에 넣고, 끝나면 바로 이어서 실행
    reply = handle_auto_sell(None, event_check=event_check, defer_if_busy=True)
    if reply and not reply.startswith("자동매도 진단 시작"):
        send_message(reply)


def _wait_until_entry_start(hhmm: str) -> None:
    """진입 필터 시작(기본 09:10) 전에 돈 정기 매수는 허용 시각까지 기다린다."""
    try:
        from utils.settings import get_entry_guard

        start = str((get_entry_guard() or {}).get("start") or "09:10")
        hour_s, minute_s = start.split(":", 1)
        now = datetime.now()
        target = now.replace(hour=int(hour_s), minute=int(minute_s), second=0, microsecond=0)
    except Exception as exc:
        print(f"[exit_scheduler] {hhmm} 진입 시작 시각 확인 실패: {exc}", flush=True)
        return
    wait = (target - now).total_seconds()
    if wait <= 0 or wait > 20 * 60:
        return
    print(f"[exit_scheduler] {hhmm} 정기 auto buy — 진입 허용 {start} 까지 {int(wait)}초 대기", flush=True)
    _stop_event.wait(wait)


def _run_auto_buy(hhmm: str) -> None:
    """정기 auto buy — settings auto_buy_schedule (budget·cond_seq·news).

    budget≤0 이면 D+2 추정예수금 전액으로 실행한다.
    """
    from telegram.commands.auto_cmd import handle_auto
    from utils.market_hours import is_trading_session

    host = _logged_in_host()
    if not host or not is_trading_session():
        print(f"[exit_scheduler] {hhmm} 정기 auto buy 건너뜀 (로그인·장 시간·휴장)", flush=True)
        return "skipped"
    try:
        from utils.control_worker import auto_buy_paused

        if auto_buy_paused():
            print(f"[exit_scheduler] {hhmm} 정기 auto buy 건너뜀 (원격 일시정지)", flush=True)
            return "skipped"
    except Exception as exc:
        print(f"[exit_scheduler] 원격 일시정지 확인 실패: {exc}", flush=True)
    _wait_until_entry_start(hhmm)
    if _stop_event.is_set():
        return "skipped"
    cfg = get_auto_buy_schedule()
    budget = int(cfg.get("budget") or 0)
    cond = str(cfg.get("cond_seq") or "0,1,2,3,4").replace(",", " ")
    news = " news" if cfg.get("news") else ""
    budget_label = f"{budget:,}원"
    if budget <= 0:
        try:
            from trading.auto_buy import available_deposit

            budget = available_deposit(host)
        except Exception as exc:
            msg = f"[정기 자동매수 {hhmm}] 예수금 조회 실패 — 실행 취소: {exc}"
            print(f"[exit_scheduler] {msg}", flush=True)
            send_message(msg)
            return
        if budget < 10_000:
            msg = f"[정기 자동매수 {hhmm}] 예수금 {budget:,}원 부족 — 실행 취소"
            print(f"[exit_scheduler] {msg}", flush=True)
            send_message(msg)
            return "skipped"
        budget_label = f"최대 예수금 {budget:,}원"
    cmd = f"auto buy {budget} {cond}{news}".strip()
    print(f"[exit_scheduler] {hhmm} 정기 auto buy: {cmd}", flush=True)
    send_message(f"[정기 자동매수 {hhmm}] {budget_label} · {cmd} 실행을 시작합니다.")
    # auto sell 등 다른 분석 중이면 스킵하지 않고 대기열 → 분석 종료 직후 이어서 실행
    reply = handle_auto(cmd, defer_if_busy=True)
    if reply:
        send_message(reply)


def _run_recm_perf() -> None:
    from trading.recm_log import update_forward_returns

    host = _logged_in_host()
    if not host:
        return "skipped"
    try:
        filled, still = update_forward_returns(host)
    except Exception as exc:
        print(f"[exit_scheduler] recm 성과 갱신 실패: {exc}", flush=True)
        raise
    print(f"[exit_scheduler] recm 성과 갱신 {filled}칸 (기간 미도래 {still}행)", flush=True)
    if filled:
        send_message(f"[recm 성과 자동 갱신] 5·10·20거래일 수익률 {filled}칸 채움 · 기간 미도래 {still}행 (recm perf 로 확인)")
    _run_signal_perf(host)


def _run_signal_perf(host: str) -> None:
    """복기용 추천·판단 성과(signal_log) 수익률 채우기 — recm 성과 갱신과 같은 시각."""
    from trading.signal_log import update_forward_returns

    try:
        filled, still = update_forward_returns(host)
    except Exception as exc:
        print(f"[exit_scheduler] 복기 성과 갱신 실패: {exc}", flush=True)
        return
    print(f"[exit_scheduler] 복기 성과 갱신 {filled}칸 (기간 미도래 {still}행)", flush=True)
    if filled:
        send_message(f"[복기 성과 자동 갱신] 종합 점수·대응 액션 5·10·20거래일 수익률 {filled}칸 채움 (복기 로 확인)")


def _run_auto_position_review() -> None:
    """키움 auto 보유 Gemini 리뷰 (주문 없음)."""
    host = _logged_in_host()
    if not host:
        print("[exit_scheduler] auto review 건너뜀 (로그인 아님)", flush=True)
        return "skipped"
    try:
        from trading.auto_position_advisor import run_review

        text = run_review(host).format()
        send_message(text)
        print(f"[exit_scheduler] auto review\n{text}", flush=True)
    except Exception as exc:
        print(f"[exit_scheduler] auto review 실패: {exc}", flush=True)
        raise


def _run_watch_real_eod() -> None:
    """장후 watch real jsonl 다이제스트 (로그인 불필요)."""
    try:
        from trading.external_review_log import format_day_digest

        text = format_day_digest()
        send_message(text)
        print(f"[exit_scheduler] watch real EOD digest\n{text}", flush=True)
    except Exception as exc:
        print(f"[exit_scheduler] watch real EOD 실패: {exc}", flush=True)
        raise


def _run_watch_real(account: str, hhmm: str, mode: str = "eval") -> None:
    """타사 계좌 정기 점검 — mode=eval|anal. watch real / kis watch real.

    조조(08:xx)·장후(16~20시) 슬롯도 돌린다. 장 시간 게이트 없음 — 로그인만 확인.
    """
    from telegram.commands.watch_real_cmd import handle_watch_real

    mode = mode if mode in ("eval", "anal") else "eval"
    cmd_tail = f"anal {account}" if mode == "anal" else account
    use_kis = account in ("한투", "삼증")
    if use_kis:
        try:
            from kis.kis_session import is_logged_in as kis_logged_in

            use_kis = kis_logged_in()
        except Exception:
            use_kis = False

    if use_kis:
        # 한투 실잔고 sync dry-run TG 안내는 제외 (수동: kis watch real 한투 sync)
        from telegram.commands.kis_watch_real_cmd import handle_kis_watch_real

        print(f"[exit_scheduler] {hhmm} 타사 계좌 정기 점검({mode}): kis watch real {cmd_tail}", flush=True)
        reply = handle_kis_watch_real(cmd_tail)
        if reply:
            send_message(f"[정기 계좌 점검 {hhmm} · KIS · {mode} · {account}] {reply}")
        return

    if not _logged_in_host():
        print(f"[exit_scheduler] {hhmm} 타사 계좌 정기 점검({account}) 건너뜀 (로그인 아님)", flush=True)
        return "skipped"
    print(f"[exit_scheduler] {hhmm} 타사 계좌 정기 점검({mode}): watch real {cmd_tail}", flush=True)
    reply = handle_watch_real(cmd_tail)
    if reply:
        send_message(f"[정기 계좌 점검 {hhmm} · {mode} · {account}] {reply}")


def _run_git_sync() -> None:
    """매일 GitHub 자동 업로드 — 변경이 있을 때만 커밋·푸시하고 결과(성공·실패)를 텔레그램으로. 변경 없으면 조용히 넘어감."""
    from utils.git_sync import NO_CHANGES_TEXT, default_message, sync

    message = default_message().replace("auto: sync", "auto: daily sync", 1)
    result = sync(message, notify=True)
    print(f"[exit_scheduler] GitHub 자동 업로드: {result.message if result.message != NO_CHANGES_TEXT else '변경 없음'}", flush=True)


def _run_daily_briefing() -> None:
    """AI 시스템 점검 브리핑 — Gemini·로컬 기록만 쓰므로 로그인·장 시간과 무관하게 실행."""
    from telegram.daily_reviewer import run_daily_briefing

    try:
        run_daily_briefing()
    except Exception as exc:
        print(f"[exit_scheduler] 데일리 브리핑 실패: {exc}", flush=True)
        _run_dev_prompt_queue_notify()
        raise
    _run_dev_prompt_queue_notify()


def _run_dev_prompt_queue_notify() -> None:
    """로컬 dev_prompts/ 신규 md 대기 시 텔레그램 안내 (중복 알림 억제는 스크립트 내부)."""
    try:
        import runpy
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "scripts" / "notify_dev_prompt_queue.py"
        runpy.run_path(str(path), run_name="__main__")
        print("[exit_scheduler] dev_prompt_queue notify done", flush=True)
    except SystemExit as exc:
        print(f"[exit_scheduler] dev_prompt_queue notify exit={exc.code}", flush=True)
    except Exception as exc:
        print(f"[exit_scheduler] dev_prompt_queue notify 실패: {exc}", flush=True)


def _run_quant_lab() -> str:
    from trading.quant_lab import run_lab

    report = run_lab(notify=True)
    if not report.get("ok"):
        return str(report.get("error") or "퀀트 랩 실패")
    return f"표본 {report.get('sample_count', 0)}건"


def _run_hold_close() -> str:
    from trading.hold_expiry_schedule import run_hold_period_schedule

    return run_hold_period_schedule("close")


def _run_hold_catchup() -> str:
    from trading.hold_expiry_schedule import run_hold_period_schedule

    return run_hold_period_schedule("catchup")


def _loop() -> None:
    print("정기 매도 진단·추천 성과 스케줄러 시작", flush=True)
    while not _stop_event.is_set():
        record_scheduler_heartbeat("exit")
        now = datetime.now()
        weekday = now.weekday() < 5
        from utils.krx_calendar import is_krx_trading_day

        trading_day = is_krx_trading_day(now)
        today, hhmm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
        try:
            sell_cfg = get_auto_sell_settings()
            schedule = sell_cfg["schedule"] if trading_day and sell_cfg.get("enabled", True) else []
            buy_cfg = get_auto_buy_schedule()
            buy_schedule = buy_cfg["schedule"] if trading_day and buy_cfg.get("enabled", True) else []
            perf_time = get_recm_perf_time() if weekday else ""
            real_jobs = get_watch_real_jobs() if weekday else []
            wr_log = get_watch_real_log() if weekday else {}
            auto_adv = get_auto_position_advisor() if weekday else {}
            briefing = get_daily_briefing()
            git_time = get_git_sync_time()
        except Exception as exc:
            print(f"[exit_scheduler] 설정 읽기 실패: {exc}", flush=True)
            schedule, buy_schedule, perf_time, real_jobs, wr_log, auto_adv, briefing, git_time = (
                [],
                [],
                "",
                [],
                {},
                {},
                {},
                "",
            )
        jobs = [(t, "sell", _run_sell_diagnosis, (t,)) for t in schedule]
        jobs += [(t, f"buy-{t}", _run_auto_buy, (t,)) for t in buy_schedule]
        jobs += [
            (t, f"real-{account}-{mode}", _run_watch_real, (account, t, mode))
            for account, t, mode in real_jobs
        ]
        if perf_time:
            jobs.append((perf_time, "perf", _run_recm_perf, ()))
        eod_time = str((wr_log or {}).get("eod_digest_time") or "").strip()
        if weekday and (wr_log or {}).get("eod_digest", True) and eod_time:
            jobs.append((eod_time, "real-eod", _run_watch_real_eod, ()))
        if weekday and (auto_adv or {}).get("enabled", True):
            for t in (auto_adv or {}).get("schedule") or []:
                jobs.append((str(t), f"auto-adv-{t}", _run_auto_position_review, ()))
        if briefing.get("enabled") and briefing.get("time") and (weekday or briefing.get("weekends", True)):
            jobs.append((str(briefing["time"]), "briefing", _run_daily_briefing, ()))
        if git_time:
            jobs.append((git_time, "gitsync", _run_git_sync, ()))
        if trading_day:
            jobs.append(("15:15", "hold-close", _run_hold_close, ()))
            jobs.append(("10:00", "hold-catchup", _run_hold_catchup, ()))
            try:
                from trading.quant_lab import lab_settings

                lab_cfg = lab_settings()
                lab_time = str(lab_cfg.get("auto_schedule_time") or "").strip()
                if lab_cfg.get("enabled", True) and lab_time:
                    jobs.append((lab_time, "quant-lab", _run_quant_lab, ()))
            except Exception as exc:
                print(f"[exit_scheduler] 퀀트 랩 일정 확인 실패: {exc}", flush=True)
        for at, kind, fn, args in jobs:
            key = f"{today} {at} {kind}"
            if hhmm == at and key not in _done:
                _done.add(key)
                if kind.startswith("buy-"):
                    job_key = "buy"
                elif kind == "real-eod":
                    job_key = "eod_digest"
                elif kind.startswith("real-"):
                    job_key = "real"
                elif kind.startswith("auto-adv-"):
                    job_key = "auto_adv"
                elif kind == "hold-close":
                    job_key = "hold_close"
                elif kind == "hold-catchup":
                    job_key = "hold_catchup"
                else:
                    job_key = kind
                threading.Thread(
                    target=run_recorded_job,
                    args=(job_key, fn, *args),
                    kwargs={"scheduler": "exit", "slot": at},
                    name=f"exit-{kind}",
                    daemon=True,
                ).start()
        # 장 개시 직후: 유예된 watch sell 승인 대기 활성화 (하루 1회)
        try:
            from utils.market_hours import is_trading_session
            from trading.deferred_sell import activate_deferred_sells

            defer_key = f"{today} defer-sell"
            if trading_day and is_trading_session() and defer_key not in _done:
                _done.add(defer_key)
                host = _logged_in_host()
                if host:
                    threading.Thread(
                        target=run_recorded_job,
                        args=("deferred_sells", activate_deferred_sells, host),
                        kwargs={"scheduler": "exit", "slot": _market_start_slot()},
                        name="exit-defer-sell",
                        daemon=True,
                    ).start()
        except Exception as exc:
            print(f"[exit_scheduler] defer sell: {exc}", flush=True)
        # 장 개시 1회: 야간 기동 때 생략한 자동청산·분할매매 감시 재개
        try:
            from utils.market_hours import is_trading_session

            resume_key = f"{today} resume-monitors"
            if trading_day and is_trading_session() and resume_key not in _done:
                _done.add(resume_key)

                def _resume_monitors() -> None:
                    from trading.auto_stop import resume_auto_stops
                    from trading.fractional_manager import manager as fractional

                    for msg in (resume_auto_stops(), fractional.resume()):
                        if msg:
                            send_message(msg)

                threading.Thread(
                    target=run_recorded_job,
                    args=("resume_monitors", _resume_monitors),
                    kwargs={"scheduler": "exit", "slot": _market_start_slot()},
                    name="exit-resume-monitors",
                    daemon=True,
                ).start()
        except Exception as exc:
            print(f"[exit_scheduler] resume monitors: {exc}", flush=True)
        try:
            from telegram.elevate_scheduler import tick as elevate_tick

            elevate_tick(now)
        except Exception as exc:
            print(f"[exit_scheduler] elevate tick: {exc}", flush=True)
        # 장중: 방치된 매수·매도 미체결을 주기적으로 추격
        try:
            from utils.market_hours import is_trading_session
            from trading.buy_followup import reconcile_unfilled_buys
            from trading.sell_followup import reconcile_unfilled_sells

            recon_key = f"{today} {hhmm} order-reconcile"
            if trading_day and is_trading_session() and recon_key not in _done:
                _done.add(recon_key)
                host = _logged_in_host()
                if host:
                    nb = reconcile_unfilled_buys(host)
                    if nb:
                        print(f"[exit_scheduler] 매수 미체결 추격 {nb}건 시작", flush=True)
                    ns = reconcile_unfilled_sells(host)
                    if ns:
                        print(f"[exit_scheduler] 매도 미체결 추격 {ns}건 시작", flush=True)
        except Exception as exc:
            print(f"[exit_scheduler] order reconcile: {exc}", flush=True)
        if _stop_event.wait(timeout=max(60 - now.second, 1)):
            break


def start_exit_scheduler() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop_event.clear()
    _thread = threading.Thread(target=_loop, name="exit-scheduler", daemon=True)
    _thread.start()


def stop_exit_scheduler() -> None:
    _stop_event.set()
