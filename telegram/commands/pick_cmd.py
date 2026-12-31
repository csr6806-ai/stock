"""pick — 내일의 매수 후보 (조건검색 종목 전체 analyze → 주포 지지선 우선 상위 N개).

  pick                 설정값(조건식·후보 수)으로 지금 실행
  pick {조건식} [개수]  조건식·후보 수를 지정해 지금 실행
  pick on | off        평일 자동 실행(기본 21:00, 장 마감 후 확정 수급) 켜기/끄기
  pick status          자동 실행 설정 확인
  pick am              오전 매수 후보: 지금 시세·당일 수급으로 조건검색 종목을 새로 채점 (전날 목록과 비교 없음)
  pick am on | off     평일 오전(기본 09:30) 매수 후보 자동 실행 켜기/끄기
"""

from __future__ import annotations

import threading

from telegram.analysis_gate import analysis_lock, release_analysis_lock, set_notify
from telegram.tel_send import send_html_blocks, send_message

set_notify(send_message)
from trading.morning_pick import morning_blocks, run_morning
from trading.nextday_pick import MAX_STOCKS, MarketClosedError, pick_blocks, run_pick
from utils.condition_names import condition_label
from utils.helpers import login_host as _login_host
from utils.settings import get_nextday_pick, set_nextday_pick_enabled

USAGE = (
    "사용법: pick [조건식번호] [후보수] (예: pick, pick 1 3)\n"
    "  pick on | off — 평일 자동 실행 켜기/끄기 · pick status — 설정 확인\n"
    "  pick am — 오전 매수 후보(지금 시세로 새로 선정) 지금 실행 · pick am on | off — 평일 오전 자동 켜기/끄기\n"
    "  pick gap — 시초가 갭 대기 큐 현황 (VWAP·체결강도 재검증 / 만료 폐기)"
)
_LOCK_WAIT_SEC = 600


def execute_pick(cond_seq: str, top_n: int, *, scheduled: bool = False) -> tuple[bool, str]:
    """분석 락을 잡고 실행·전송. 예약 실행은 진행 중인 analyze 가 끝날 때까지 기다린다."""
    host = _login_host()
    if not host:
        send_message("[pick] 로그인이 필요합니다. 내일의 매수 후보를 만들지 못했습니다.")
        return False, "로그인이 필요합니다"
    acquired = analysis_lock.acquire(timeout=_LOCK_WAIT_SEC) if scheduled else analysis_lock.acquire(blocking=False)
    if not acquired:
        send_message("[pick] 다른 분석이 진행 중이라 실행하지 못했습니다.")
        return False, "다른 분석이 진행 중"
    try:
        result = run_pick(host, cond_seq, require_today=scheduled, progress=send_message, top_n=top_n)
        send_html_blocks(pick_blocks(result, top_n))
        return True, "익일 추천 실행"
    except MarketClosedError as exc:
        send_message(f"[pick] 휴장일로 보여 건너뜁니다. ({exc})")
        return False, f"휴장일 ({exc})"
    except Exception as exc:
        print(f"[pick] 오류: {exc}", flush=True)
        send_message(f"[pick] 내일의 매수 후보 생성 실패: {exc}")
        return False, f"익일 추천 실패: {exc}"
    finally:
        release_analysis_lock()


def execute_morning(*, scheduled: bool = False, cond_seq: str | None = None) -> tuple[bool, str]:
    """오전 매수 후보: 조건검색 종목을 지금 시세·당일 수급으로 새로 채점해 전송 (전날 목록과 비교 없음)."""
    host = _login_host()
    if not host:
        send_message("[morning] 로그인이 필요합니다. 오전 매수 후보를 만들지 못했습니다.")
        return False, "로그인이 필요합니다"
    acquired = analysis_lock.acquire(timeout=_LOCK_WAIT_SEC) if scheduled else analysis_lock.acquire(blocking=False)
    if not acquired:
        send_message("[morning] 다른 분석이 진행 중이라 실행하지 못했습니다.")
        return False, "다른 분석이 진행 중"
    try:
        cfg = get_nextday_pick()
        seq = (cond_seq or "").strip() or (cfg.get("morning_cond_seq") or "").strip() or cfg["cond_seq"]
        result = run_morning(host, seq, cfg["top_n"], require_today=scheduled, progress=send_message)
        send_html_blocks(morning_blocks(result))
        return True, "오전 추천 실행"
    except MarketClosedError as exc:
        send_message(f"[morning] 휴장일로 보여 건너뜁니다. ({exc})")
        return False, f"휴장일 ({exc})"
    except Exception as exc:
        print(f"[morning] 오류: {exc}", flush=True)
        send_message(f"[morning] 오전 매수 후보 생성 실패: {exc}")
        return False, f"오전 추천 실패: {exc}"
    finally:
        release_analysis_lock()


def _status() -> str:
    cfg = get_nextday_pick()
    state = "켜짐" if cfg["enabled"] else "꺼짐"
    morning = "켜짐" if cfg["morning_enabled"] else "꺼짐"
    return (
        f"내일의 매수 후보 자동 실행: {state}\n"
        f"  평일 {cfg['time']} · {condition_label(cfg['cond_seq'])} · 후보 {cfg['top_n']}개 "
        f"(최대 {cfg.get('max_scan_stocks', MAX_STOCKS)}종목 분석)\n"
        f"오전 매수 후보: {morning}\n"
        f"  평일 {cfg['morning_time']} · 그 시점 시세·당일 수급으로 조건검색 종목 새로 채점 (전날 목록 비교 없음)\n"
        "  변경: config/data/settings.json 의 nextday_pick (morning_enabled·morning_time)\n"
        '  확인: 기존 config/data/settings.json에 "cond_seq": "0"이 저장되어 있으면 '
        '"0,1,2,3,4,5"로 갱신해야 즉시 반영된다'
    )


def _handle_morning(args: list[str]) -> str:
    sub = args[0].lower() if args else ""
    if sub in ("on", "off") and len(args) == 1:
        set_nextday_pick_enabled(sub == "on", "morning_enabled")
        return _status()
    cond_arg = ""
    if args:
        if len(args) != 1:
            return USAGE
        cond_arg = args[0]
    if not _login_host():
        return "로그인이 필요합니다."
    if analysis_lock.locked():
        return "이미 분석이 진행 중입니다. 완료 후 다시 시도해 주세요."
    threading.Thread(
        target=execute_morning,
        kwargs={"cond_seq": cond_arg or None},
        name="morning-pick",
        daemon=True,
    ).start()
    return (
        f"[morning] 오전 매수 후보 분석을 시작합니다. (지금 시세 기준 새로 선정 · 종목당 약 5초 · 최대 {MAX_STOCKS}종목)"
    )


def _handle_gap() -> str:
    """갭 대기 큐 재검증·현황."""
    from trading.gap_queue import format_gap_filter_report, list_items, refresh_queue
    from utils import session

    host = session.get_host_url() or ""
    if host:
        refresh_queue(host)
    else:
        refresh_queue(None)
    items = list_items(active_only=False)
    active = [i for i in items if i.status in ("waiting", "ready")]
    deferred = [(i.label, i.gap_pct) for i in active]
    ready_n = sum(1 for i in active if i.status == "ready")
    return format_gap_filter_report(
        total=len(items),
        immediate_n=ready_n,
        deferred=deferred,
        swaps=None,
    ) + (
        "\n" + "\n".join(f"- {i.label}: {i.status} · {i.detail}" for i in items[:12])
        if items
        else "\n대기 큐가 비어 있습니다."
    )


def handle_pick(args: list[str]) -> str:
    sub = args[0].lower() if args else ""
    if sub in ("am", "morning"):
        return _handle_morning(args[1:])
    if sub in ("gap", "queue") and len(args) == 1:
        return _handle_gap()
    if sub in ("on", "off") and len(args) == 1:
        set_nextday_pick_enabled(sub == "on")
        return _status()
    if sub == "status" and len(args) == 1:
        return _status()
    if len(args) > 2:
        return USAGE
    cfg = get_nextday_pick()
    cond_seq = args[0] if args else cfg["cond_seq"]
    top_n = cfg["top_n"]
    if len(args) == 2:
        if not args[1].isdigit() or int(args[1]) < 1:
            return USAGE
        top_n = int(args[1])
    if not _login_host():
        return "로그인이 필요합니다."
    if analysis_lock.locked():
        return "이미 분석이 진행 중입니다. 완료 후 다시 시도해 주세요."
    threading.Thread(target=execute_pick, args=(cond_seq, top_n), name="pick", daemon=True).start()
    return (
        f"내일의 매수 후보 분석을 시작합니다. ({condition_label(cond_seq)} · 후보 {top_n}개, "
        f"종목당 약 5초 · 최대 {MAX_STOCKS}종목)"
    )
