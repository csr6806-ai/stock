"""통합 스케줄 조회·변경 (sched / schedule / 스케줄) — 재시작 없이 settings.json Hot-Reload."""

from __future__ import annotations

from utils.reservations import list_reservations
from utils.settings import (
    add_auto_buy_schedule_time,
    add_auto_sell_time,
    add_watch_real_time,
    del_auto_buy_schedule_time,
    del_auto_sell_time,
    del_watch_real_time,
    get_auto_buy_schedule,
    get_auto_sell_settings,
    get_daily_briefing,
    get_git_sync_time,
    get_kis,
    get_login_renewal,
    get_market_hours,
    get_nextday_pick,
    get_recm_perf_time,
    get_watch_real_schedule_full,
    normalize_hhmm,
    parse_hhmm_list,
    reset_schedules,
    set_auto_buy_schedule,
    set_auto_buy_schedule_enabled,
    set_auto_sell_enabled,
    set_auto_sell_schedule,
    set_daily_briefing,
    set_git_sync,
    set_login_renewal,
    set_nextday_pick_enabled,
    set_nextday_pick_time,
    set_recm_perf_time,
    set_watch_real_account_mode,
    set_watch_real_account_times,
    set_watch_real_enabled,
    set_watch_real_mode,
)

_SEP = "===================="

_ALIASES: dict[str, str] = {
    "renewal": "renewal",
    "login": "renewal",
    "토큰": "renewal",
    "로그인갱신": "renewal",
    "morning": "morning",
    "pick_am": "morning",
    "am": "morning",
    "오전후보": "morning",
    "오전매수": "morning",
    "pick": "pick",
    "nextday": "pick",
    "내일후보": "pick",
    "야간매수": "pick",
    "sell": "sell",
    "autosell": "sell",
    "매도": "sell",
    "매도진단": "sell",
    "buy": "buy",
    "autobuy": "buy",
    "매수": "buy",
    "자동매수": "buy",
    "perf": "perf",
    "recmperf": "perf",
    "성과": "perf",
    "성과갱신": "perf",
    "briefing": "briefing",
    "점검": "briefing",
    "브리핑": "briefing",
    "gitsync": "gitsync",
    "git": "gitsync",
    "gitpush": "gitsync",
    "깃": "gitsync",
    "백업": "gitsync",
    "real": "real",
    "타사": "real",
}

_SINGLE_KEYS = frozenset({"renewal", "morning", "pick", "perf", "briefing", "gitsync"})
_MULTI_KEYS = frozenset({"sell", "buy", "real"})


def _resolve_target(raw: str) -> tuple[str | None, str | None]:
    """(canonical, account) — real.한투 -> (real, 한투)"""
    key = raw.strip()
    lower = key.lower()
    if lower.startswith("real.") or lower.startswith("타사."):
        prefix = "real." if lower.startswith("real.") else "타사."
        account = key[len(prefix) :].strip()
        return ("real", account or None)
    canon = _ALIASES.get(lower) or _ALIASES.get(key)
    if canon:
        return (canon, None)
    return (None, None)


def _on_off(state: str) -> bool | None:
    s = state.strip().lower()
    if s in ("on", "1", "true", "켜", "켜기"):
        return True
    if s in ("off", "0", "false", "끄", "끄기"):
        return False
    return None


def _fmt_times(times: list[str]) -> str:
    return ", ".join(times) if times else "(없음)"


def _fmt_buy_budget(raw) -> str:
    """auto_buy_schedule.budget — 0이면 최대 예수금."""
    try:
        budget = int(raw or 0)
    except (TypeError, ValueError):
        budget = 0
    return "최대 예수금" if budget <= 0 else f"{budget:,}원"


def handle_sched_list() -> str:
    renewal = get_login_renewal()
    pick = get_nextday_pick()
    sell = get_auto_sell_settings()
    buy = get_auto_buy_schedule()
    real_full = get_watch_real_schedule_full()
    perf_time = get_recm_perf_time()
    briefing = get_daily_briefing()
    git_on = bool(_merged_git_enabled())
    git_time = get_git_sync_time() or str(_merged_git_block().get("time", "00:00"))
    mk_start, mk_end = get_market_hours()
    rsv_n = len(list_reservations())

    lines = [
        _SEP,
        "[1] 자동 스케줄링 현황 (재시작 없이 즉시 반영)",
        _SEP,
        f"* [{'ON' if renewal.get('enabled', True) else 'OFF'}] 토큰 갱신 (renewal): 매일 {renewal['time']}"
        + (
            f" · 한투도 함께({get_kis().get('renewal_mode', 'last')})"
            if get_kis().get("auto_renewal", True)
            else " · 한투 자동갱신 OFF"
        ),
        f"* [{'ON' if pick.get('morning_enabled') else 'OFF'}] 오전 매수 후보 (morning): 평일 {pick['morning_time']}",
        f"* [{'ON' if pick.get('enabled') else 'OFF'}] 내일의 매수 후보 (pick): 평일 {pick['time']}",
        f"* [{'ON' if sell.get('enabled', True) else 'OFF'}] 정기 매도 진단 (sell): 평일 {_fmt_times(sell.get('schedule') or [])}",
        f"* [{'ON' if buy.get('enabled', True) else 'OFF'}] 정기 Auto Buy (buy): 평일 {_fmt_times(buy.get('schedule') or [])}"
        f" · {_fmt_buy_budget(buy.get('budget'))} · 조건 {buy.get('cond_seq') or '-'}"
        + (" · news" if buy.get("news") else ""),
    ]
    if real_full.get("enabled", True) and real_full.get("accounts"):
        default_mode = real_full.get("mode", "eval")
        account_modes = real_full.get("account_modes") or {}
        lines.append(f"* [ON] 타사 계좌 점검 (real) · 기본 mode={default_mode}")
        for name, times in sorted(real_full["accounts"].items()):
            mode = account_modes.get(name) or default_mode
            lines.append(f" - {name}: 평일 {_fmt_times(times)} · {mode}")
        lines.append(" > mode 변경: sched set real mode anal|eval · sched set real.{계좌} mode anal|eval")
    else:
        lines.append("* [OFF] 타사 계좌 점검 (real)")

    perf_label = f"평일 {perf_time}" if perf_time else "꺼짐"
    lines.append(f"* [{'ON' if perf_time else 'OFF'}] 추천·복기 성과 갱신 (perf): {perf_label}")

    wknd = "매일(주말 포함)" if briefing.get("weekends", True) else "평일"
    auto_fix = " · 오류 시 자동수정" if briefing.get("auto_fix", True) else ""
    lines.append(
        f"* [{'ON' if briefing.get('enabled', True) and briefing.get('time') else 'OFF'}]"
        f" AI 시스템 브리핑 (briefing): {wknd} {briefing.get('time', '')}{auto_fix}",
    )
    lines.append(
        f"* [{'ON' if git_on and git_time else 'OFF'}] GitHub 자동 업로드 (gitsync): 매일 {git_time or '(없음)'}",
    )
    from utils.settings import get_elevate_cycle
    from telegram.elevate_scheduler import next_slot_hint

    elev = get_elevate_cycle()
    elev_iv = int(elev.get("interval_min", 10))
    elev_mode = str(elev.get("lane_mode", "trading"))
    if elev.get("enabled"):
        slots = ",".join(f":{m:02d}" for m in range(0, 60, elev_iv)[:6])
        lines.append(
            f"* [ON] AI 고도화 제안 (elevate/고도화): {elev_iv}분마다 ({slots}…) · {elev_mode}"
            f" · 다음 약 {next_slot_hint(interval_min=elev_iv)}"
        )
    else:
        lines.append("* [OFF] AI 고도화 제안 (elevate/고도화) — 텔레그램 `고도화 on`")
    lines.extend(
        [
            _SEP,
            f"* 장 운영시간 (mkhr): {mk_start} ~ {mk_end} · 사용자 예약 (rsv): {rsv_n}건",
            "> 변경: sched set {대상} {HH:MM} · 추가/삭제: sched add|del {sell|buy|real.계좌} {HH:MM} · 토글: sched on|off {대상}",
            "> 고도화: `고도화 on|off|now` (interval은 settings elevate_cycle.interval_min)",
        ],
    )
    return "\n".join(lines)


def _merged_git_block() -> dict:
    from utils.settings import _merged_block

    return _merged_block("git_sync")


def _merged_git_enabled() -> bool:
    return bool(_merged_git_block().get("enabled", True))


def _change_done(target_label: str, target_key: str, before: str, after: str) -> str:
    return "\n".join(
        [
            _SEP,
            "[1] 스케줄 변경 완료 (Hot-Reload)",
            _SEP,
            f"* 대상: {target_label} ({target_key})",
            f"* 변경: {before} -> {after}",
            "> config/data/settings.json 저장 완료 — 재시작 없이 즉시 적용됩니다.",
        ],
    )


def _target_label(key: str, account: str | None = None) -> str:
    labels = {
        "renewal": "토큰 갱신",
        "morning": "오전 매수 후보",
        "pick": "내일의 매수 후보",
        "sell": "정기 매도 진단",
        "buy": "정기 Auto Buy",
        "real": "타사 계좌 점검",
        "perf": "추천·복기 성과 갱신",
        "briefing": "AI 시스템 브리핑",
        "gitsync": "GitHub 자동 업로드",
    }
    if key == "real" and account:
        return f"타사 계좌 ({account})"
    return labels.get(key, key)


def handle_sched(args: list[str]) -> str:
    if not args or args[0].lower() == "list":
        return handle_sched_list()

    if len(args) >= 3 and args[0].lower() == "briefing" and args[1].lower() == "weekends":
        flag = _on_off(args[2])
        if flag is None:
            return "weekends 는 on 또는 off 로 입력하세요."
        before = "주말 포함" if get_daily_briefing().get("weekends", True) else "평일만"
        set_daily_briefing(weekends=flag)
        after = "주말 포함" if flag else "평일만"
        return _change_done("AI 시스템 브리핑 주말", "briefing", before, after)

    action = args[0].lower()
    rest = args[1:]

    if action == "reset":
        target_raw = rest[0] if rest else None
        if target_raw:
            canon, acct = _resolve_target(target_raw)
            if acct:
                return "부분 reset은 real.계좌 단위를 지원하지 않습니다. sched reset real 또는 sched reset 으로 전체를 복원하세요."
            if canon is None:
                return f"알 수 없는 스케줄 대상: {target_raw}"
            try:
                reset_schedules(canon)
            except KeyError:
                return f"알 수 없는 스케줄 대상: {target_raw}"
            return _change_done(_target_label(canon), canon, "사용자 설정", "기본값")
        reset_schedules(None)
        try:
            from telegram.login_renewal import reset_renewal_settings

            reset_renewal_settings()
        except Exception:
            pass
        return _change_done("전체 스케줄 8종", "all", "사용자 설정", "settings-default.json 기본값")

    if action in ("on", "off"):
        if not rest:
            return "사용법: sched on|off {대상} (예: sched off sell)"
        canon, account = _resolve_target(rest[0])
        if canon is None:
            return f"알 수 없는 스케줄 대상: {rest[0]}"
        enabled = action == "on"
        if canon == "renewal":
            set_login_renewal(enabled=enabled)
            from telegram.login_renewal import wake_scheduler

            wake_scheduler()
        elif canon == "morning":
            set_nextday_pick_enabled(enabled, key="morning_enabled")
        elif canon == "pick":
            set_nextday_pick_enabled(enabled, key="enabled")
        elif canon == "sell":
            set_auto_sell_enabled(enabled)
        elif canon == "buy":
            set_auto_buy_schedule_enabled(enabled)
        elif canon == "real":
            if account:
                return "real.계좌 단위 on/off는 지원하지 않습니다. sched on|off real 또는 sched set real.{계좌} {시각} 을 사용하세요."
            set_watch_real_enabled(enabled)
        elif canon == "perf":
            if enabled:
                defaults = _default_recm_perf()
                set_recm_perf_time(defaults)
            else:
                set_recm_perf_time("")
        elif canon == "briefing":
            set_daily_briefing(enabled=enabled)
        elif canon == "gitsync":
            set_git_sync(enabled=enabled)
        state = "ON" if enabled else "OFF"
        return _change_done(_target_label(canon, account), canon, state, state)

    if action == "set" and len(rest) >= 2 and rest[0].lower() == "briefing":
        sub = rest[1].lower()
        if sub in ("weekends", "autofix", "auto_fix"):
            if len(rest) < 3:
                return f"사용법: sched set briefing {sub} on|off"
            flag = _on_off(rest[2])
            if flag is None:
                return f"{sub} 는 on 또는 off 로 입력하세요."
            if sub == "weekends":
                before = "주말 포함" if get_daily_briefing().get("weekends", True) else "평일만"
                set_daily_briefing(weekends=flag)
                after = "주말 포함" if flag else "평일만"
                return _change_done("AI 시스템 브리핑 주말", "briefing", before, after)
            before = "ON" if get_daily_briefing().get("auto_fix", True) else "OFF"
            set_daily_briefing(auto_fix=flag)
            after = "ON" if flag else "OFF"
            return _change_done("AI 시스템 브리핑 자동수정", "briefing", before, after)

    if action in ("set", "add", "del"):
        if len(rest) < 2:
            return f"사용법: sched {action} {{대상}} {{HH:MM[, ...]}}"
        canon, account = _resolve_target(rest[0])
        if canon is None:
            return f"알 수 없는 스케줄 대상: {rest[0]}"
        times_raw = " ".join(rest[1:])

        if action == "set":
            return _handle_set(canon, account, times_raw)
        if action in ("add", "del"):
            if canon not in _MULTI_KEYS:
                return f"{canon} 은(는) 단일 시각 대상입니다. sched set {_label_for(canon)} {{HH:MM}} 을 사용하세요."
            if canon == "sell":
                return _handle_add_del_sell(action, times_raw)
            if canon == "buy":
                return _handle_add_del_buy(action, times_raw)
            if canon == "real":
                if not account:
                    return "사용법: sched add|del real.{{계좌명}} {{HH:MM}}"
                return _handle_add_del_real(account, action, times_raw)

    return (
        "사용법:\n"
        "  sched | sched list — 전체 조회\n"
        "  sched set {대상} {HH:MM} — 시각 변경\n"
        "  sched add|del sell|buy|real.계좌 {HH:MM}\n"
        "  sched set real mode anal|eval · sched set real.{계좌} mode anal|eval\n"
        "  sched on|off {대상} · sched reset [{대상}]\n"
        "  sched set briefing weekends on|off\n"
        "  sched set briefing autofix on|off"
    )


def _label_for(canon: str) -> str:
    m = {"renewal": "renewal", "morning": "morning", "pick": "pick", "perf": "perf", "briefing": "briefing", "gitsync": "gitsync"}
    return m.get(canon, canon)


def _default_recm_perf() -> str:
    from utils.settings import DEFAULT_FILE, load_json

    return str(load_json(DEFAULT_FILE).get("recm_perf_time", "16:10"))


def _handle_set(canon: str, account: str | None, times_raw: str) -> str:
    if canon in _SINGLE_KEYS:
        parsed = parse_hhmm_list(times_raw)
        if parsed is None or len(parsed) != 1:
            return "단일 시각 대상에는 HH:MM 하나만 입력하세요. (복수 시각은 쉼표로 구분 불가)"
        t = parsed[0]
        if canon == "renewal":
            before = get_login_renewal()["time"]
            set_login_renewal(time=t)
            from telegram.login_renewal import wake_scheduler

            wake_scheduler()
            return _change_done(_target_label(canon), canon, before, t)
        if canon == "morning":
            before = get_nextday_pick()["morning_time"]
            set_nextday_pick_time("morning_time", t)
            return _change_done(_target_label(canon), canon, before, t)
        if canon == "pick":
            before = get_nextday_pick()["time"]
            set_nextday_pick_time("time", t)
            return _change_done(_target_label(canon), canon, before, t)
        if canon == "perf":
            before = get_recm_perf_time() or "꺼짐"
            set_recm_perf_time(t)
            return _change_done(_target_label(canon), canon, before, t)
        if canon == "briefing":
            before = str(get_daily_briefing().get("time", ""))
            set_daily_briefing(time=t)
            return _change_done(_target_label(canon), canon, before, t)
        if canon == "gitsync":
            before = get_git_sync_time() or str(_merged_git_block().get("time", ""))
            set_git_sync(time=t)
            return _change_done(_target_label(canon), canon, before, t)

    if canon == "sell":
        parsed = parse_hhmm_list(times_raw)
        if parsed is None:
            return "시각 형식이 올바르지 않습니다. 24시간제 HH:MM (00:00~23:59) 로 입력하세요."
        before = _fmt_times(get_auto_sell_settings().get("schedule") or [])
        after_list = set_auto_sell_schedule(parsed)
        return _change_done(_target_label(canon), canon, before, _fmt_times(after_list))

    if canon == "buy":
        parsed = parse_hhmm_list(times_raw)
        if parsed is None:
            return "시각 형식이 올바르지 않습니다. 24시간제 HH:MM (00:00~23:59) 로 입력하세요."
        before = _fmt_times(get_auto_buy_schedule().get("schedule") or [])
        after_list = set_auto_buy_schedule(parsed)
        cfg = get_auto_buy_schedule()
        detail = (
            f"{_fmt_times(after_list)} · {_fmt_buy_budget(cfg['budget'])} · 조건 {cfg['cond_seq']}"
            + (" · news" if cfg.get("news") else "")
        )
        return _change_done(_target_label(canon), canon, before, detail)

    if canon == "real":
        tokens = times_raw.split()
        if tokens and tokens[0].lower() == "mode":
            if len(tokens) < 2:
                return "사용법: sched set real mode anal|eval · sched set real.{계좌} mode anal|eval"
            mode_raw = tokens[1]
            if mode_raw.lower() not in ("eval", "anal"):
                return "mode 는 eval 또는 anal 만 가능합니다."
            full = get_watch_real_schedule_full()
            if account:
                before = full.get("account_modes", {}).get(account) or full.get("mode", "eval")
                after = set_watch_real_account_mode(account, mode_raw)
                return _change_done(_target_label(canon, account) + " mode", f"real.{account}.mode", before, after)
            before = full.get("mode", "eval")
            after = set_watch_real_mode(mode_raw)
            return _change_done("타사 계좌 점검 기본 mode", "real.mode", before, after)
        if not account:
            return "사용법: sched set real.{계좌명} {HH:MM[, ...]} · sched set real mode anal|eval"
        parsed = parse_hhmm_list(times_raw)
        if parsed is None:
            return "시각 형식이 올바르지 않습니다. 24시간제 HH:MM (00:00~23:59) 로 입력하세요."
        before = _fmt_times(get_watch_real_schedule_full()["accounts"].get(account, []))
        after_list = set_watch_real_account_times(account, parsed)
        return _change_done(_target_label(canon, account), f"real.{account}", before, _fmt_times(after_list))

    return f"알 수 없는 대상: {canon}"


def _handle_add_del_sell(action: str, times_raw: str) -> str:
    single = normalize_hhmm(times_raw.strip())
    if single is None:
        return "시각 형식이 올바르지 않습니다. HH:MM 하나를 입력하세요."
    before = _fmt_times(get_auto_sell_settings().get("schedule") or [])
    if action == "add":
        after_list, added = add_auto_sell_time(single)
        if not added:
            return f"이미 등록된 시각입니다: {single} (현재: {before})"
    else:
        after_list, removed = del_auto_sell_time(single)
        if not removed:
            return f"목록에 없는 시각입니다: {single} (현재: {before})"
    return _change_done(_target_label("sell"), "sell", before, _fmt_times(after_list))


def _handle_add_del_buy(action: str, times_raw: str) -> str:
    single = normalize_hhmm(times_raw.strip())
    if single is None:
        return "시각 형식이 올바르지 않습니다. HH:MM 하나를 입력하세요."
    before = _fmt_times(get_auto_buy_schedule().get("schedule") or [])
    if action == "add":
        after_list, added = add_auto_buy_schedule_time(single)
        if not added:
            return f"이미 등록된 시각입니다: {single} (현재: {before})"
    else:
        after_list, removed = del_auto_buy_schedule_time(single)
        if not removed:
            return f"목록에 없는 시각입니다: {single} (현재: {before})"
    return _change_done(_target_label("buy"), "buy", before, _fmt_times(after_list))


def _handle_add_del_real(account: str, action: str, times_raw: str) -> str:
    single = normalize_hhmm(times_raw.strip())
    if single is None:
        return "시각 형식이 올바르지 않습니다. HH:MM 하나를 입력하세요."
    before = _fmt_times(get_watch_real_schedule_full()["accounts"].get(account, []))
    if action == "add":
        after_list, added = add_watch_real_time(account, single)
        if not added:
            return f"이미 등록된 시각입니다: {single} (현재: {before})"
    else:
        after_list, removed = del_watch_real_time(account, single)
        if not removed:
            return f"목록에 없는 시각입니다: {single} (현재: {before})"
        if not after_list and account not in get_watch_real_schedule_full()["accounts"]:
            return _change_done(
                _target_label("real", account),
                f"real.{account}",
                before,
                "(계좌 시각 없음 — 키 제거됨)",
            )
    return _change_done(_target_label("real", account), f"real.{account}", before, _fmt_times(after_list))