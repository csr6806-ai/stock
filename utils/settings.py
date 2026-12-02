import re
from pathlib import Path

from utils.file_io import bootstrap_json, load_json, save_json

SETTINGS_DIR = Path(__file__).resolve().parent.parent / "config" / "data"
DEFAULT_FILE = SETTINGS_DIR / "settings-default.json"
SETTINGS_FILE = SETTINGS_DIR / "settings.json"
_FALLBACK_MARKET_HOURS = {"start": "09:00", "end": "15:30"}  # 기본 설정 파일조차 한 번도 못 읽었을 때만


def load_settings() -> dict:
    """settings.json (없으면 기본값으로 생성). 읽기 실패·드라이브 끊김이면 마지막 정상 값 → 그래도 없으면 기본값."""
    if not SETTINGS_FILE.exists():
        defaults = load_json(DEFAULT_FILE)
        if defaults:
            bootstrap_json(SETTINGS_FILE, defaults)
    return load_json(SETTINGS_FILE) or load_json(DEFAULT_FILE)


def save_settings(settings: dict) -> None:
    save_json(SETTINGS_FILE, settings)


def get_default_market_hours() -> tuple[str, str]:
    hours = {**_FALLBACK_MARKET_HOURS, **(load_json(DEFAULT_FILE).get("market_hours") or {})}
    return hours["start"], hours["end"]


def get_market_hours() -> tuple[str, str]:
    settings = load_settings()
    hours = settings.get("market_hours", {})
    default_start, default_end = get_default_market_hours()
    return (
        hours.get("start", default_start),
        hours.get("end", default_end),
    )


def set_market_hours(start: str, end: str) -> None:
    settings = load_settings()
    settings["market_hours"] = {"start": start, "end": end}
    save_settings(settings)


def format_rate(rate: float) -> str:
    if rate == int(rate):
        return str(int(rate))
    return str(rate)


def _parse_percent(value_raw: str) -> float | None:
    try:
        return float(value_raw.strip())
    except ValueError:
        return None


def get_take_profit_rate() -> float:
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE)
    return float(settings.get("take_profit_rate", defaults["take_profit_rate"]))


def get_stop_loss_rate() -> float:
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE)
    return float(settings.get("stop_loss_rate", defaults["stop_loss_rate"]))


def set_take_profit_rate(value_raw: str) -> float | None:
    value = _parse_percent(value_raw)
    if value is None:
        return None

    rate = abs(value)
    settings = load_settings()
    settings["take_profit_rate"] = rate
    save_settings(settings)
    return rate


def set_stop_loss_rate(value_raw: str) -> float | None:
    value = _parse_percent(value_raw)
    if value is None:
        return None

    rate = -abs(value)
    settings = load_settings()
    settings["stop_loss_rate"] = rate
    save_settings(settings)
    return rate


def get_jggs_stex_tp() -> str:
    """조건검색 CNSRREQ 거래소 구분 (K: KRX, A: 통합). 영웅문4 기본은 통합(A)인 경우가 많음."""
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE)
    tp = str(settings.get("jggs_stex_tp", defaults.get("jggs_stex_tp", "A"))).upper()
    return tp if tp in ("K", "A") else "A"


def get_trailing_stop() -> tuple[float, float]:
    """(고점대비 하락률 %, 최소 발동 수익률 %)."""
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE).get("trailing_stop", {})
    block = settings.get("trailing_stop", {})
    drawdown = float(block.get("drawdown_pct", defaults.get("drawdown_pct", 3.5)))
    min_profit = float(block.get("min_profit_pct", defaults.get("min_profit_pct", 5.0)))
    return drawdown, min_profit


def set_trailing_stop(drawdown_raw: str, min_profit_raw: str) -> tuple[float, float] | None:
    drawdown = _parse_percent(drawdown_raw)
    min_profit = _parse_percent(min_profit_raw)
    if drawdown is None or min_profit is None:
        return None
    if drawdown <= 0 or min_profit < 0:
        return None

    settings = load_settings()
    settings["trailing_stop"] = {
        "drawdown_pct": drawdown,
        "min_profit_pct": min_profit,
    }
    save_settings(settings)
    return drawdown, min_profit


def get_buy_time_settings() -> tuple[int, str]:
    """(대기 초, 모드 off|cancel|market). timeout 0 또는 off 이면 비활성."""
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE).get("buy_time", {})
    block = settings.get("buy_time", {})
    sec = int(block.get("timeout_sec", defaults.get("timeout_sec", 0)))
    mode = str(block.get("mode", defaults.get("mode", "off"))).lower()
    if sec <= 0 or mode not in ("cancel", "market"):
        return 0, "off"
    return sec, mode


def set_buy_time_cancel(seconds_raw: str) -> tuple[int, str] | None:
    try:
        sec = int(seconds_raw.strip())
    except ValueError:
        return None
    if sec < 0:
        return None
    settings = load_settings()
    if sec == 0:
        settings["buy_time"] = {"timeout_sec": 0, "mode": "off"}
    else:
        settings["buy_time"] = {"timeout_sec": sec, "mode": "cancel"}
    save_settings(settings)
    return get_buy_time_settings()


def get_sell_cooldown_hours() -> float:
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE)
    return float(
        settings.get(
            "sell_cooldown_hours",
            defaults.get("sell_cooldown_hours", 0),
        ),
    )


def get_max_holdings() -> int:
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE)
    return int(settings.get("max_holdings", defaults.get("max_holdings", 0)))


def set_max_holdings(count_raw: str) -> int | None:
    try:
        count = int(count_raw.strip())
    except ValueError:
        return None
    if count < 0:
        return None
    settings = load_settings()
    settings["max_holdings"] = count
    save_settings(settings)
    return count


def set_sell_cooldown_hours(hours_raw: str) -> float | None:
    try:
        hours = float(hours_raw.strip())
    except ValueError:
        return None
    if hours < 0:
        return None
    settings = load_settings()
    settings["sell_cooldown_hours"] = hours
    save_settings(settings)
    return hours


def set_buy_time_market(seconds_raw: str) -> tuple[int, str] | None:
    try:
        sec = int(seconds_raw.strip())
    except ValueError:
        return None
    if sec < 0:
        return None
    settings = load_settings()
    if sec == 0:
        settings["buy_time"] = {"timeout_sec": 0, "mode": "off"}
    else:
        settings["buy_time"] = {"timeout_sec": sec, "mode": "market"}
    save_settings(settings)
    return get_buy_time_settings()


def get_nextday_pick() -> dict:
    """매수 후보 배치 설정 {enabled, time(내일의 매수 후보, 기본 21:00), cond_seq, top_n,
    morning_enabled, morning_time(오전 매수 후보 · 장중 실시간 선정, 기본 09:30)}."""
    defaults = load_json(DEFAULT_FILE).get("nextday_pick", {})
    current = load_settings().get("nextday_pick", {})
    merged = {**defaults, **current}
    return {
        "enabled": bool(merged.get("enabled", True)),
        "time": str(merged.get("time", "21:00")),
        "cond_seq": str(merged.get("cond_seq", "0")),
        "top_n": max(1, int(merged.get("top_n", 3))),
        "morning_enabled": bool(merged.get("morning_enabled", True)),
        "morning_time": str(merged.get("morning_time", "09:30")),
    }


def get_auto_buy_settings() -> dict:
    """auto buy 설정 {cond_seq, min_score(recmtotal 총점 하한), max_stocks, limit_ticks(현재가 +N틱 지정가)}."""
    defaults = load_json(DEFAULT_FILE).get("auto_buy", {})
    merged = {**defaults, **load_settings().get("auto_buy", {})}
    return {
        "cond_seq": str(merged.get("cond_seq", "0")),
        "min_score": int(merged.get("min_score", 60)),
        "max_stocks": max(1, int(merged.get("max_stocks", 30))),
        "limit_ticks": max(0, int(merged.get("limit_ticks", 2))),
        "panic_mode": get_panic_mode(),
    }


PANIC_MODES = ("block", "review", "approve")


def get_panic_mode() -> str:
    """
    Panic 시장 매수 정책: block(기존처럼 매수 차단, 검토 없음) / review(기본, 패닉 추매 판정만 노출·주문 없음)
    / approve(✅ 추매 승인 종목만 텔레그램 y 승인 후 주문). 알 수 없는 값이면 review.
    """
    defaults = load_json(DEFAULT_FILE).get("auto_buy", {})
    mode = str({**defaults, **load_settings().get("auto_buy", {})}.get("panic_mode", "review")).strip().lower()
    return mode if mode in PANIC_MODES else "review"


def set_panic_mode(mode_raw: str) -> str | None:
    mode = mode_raw.strip().lower()
    if mode not in PANIC_MODES:
        return None
    settings = load_settings()
    settings["auto_buy"] = {**settings.get("auto_buy", {}), "panic_mode": mode}
    save_settings(settings)
    return mode


def get_watch_settings() -> dict:
    """관심종목 설정 {min_score(watch buy 총점 하한), top_n(watch recm·analyze 상세 표시 종목 수)}."""
    defaults = load_json(DEFAULT_FILE).get("watchlist", {})
    merged = {**defaults, **load_settings().get("watchlist", {})}
    return {
        "min_score": int(merged.get("min_score", 60)),
        "top_n": max(1, int(merged.get("top_n", 3))),
    }


def get_us_watch_settings() -> dict:
    """미국 관심종목 설정 {min_score(us watch recm 총점 하한), top_n(상세 표시 종목 수)}."""
    defaults = load_json(DEFAULT_FILE).get("us_watchlist", {})
    merged = {**defaults, **load_settings().get("us_watchlist", {})}
    return {
        "min_score": int(merged.get("min_score", 60)),
        "top_n": max(1, int(merged.get("top_n", 3))),
    }


def get_auto_sell_settings() -> dict:
    """auto sell 설정 {confirm_timeout_sec(매도 승인 대기 시간, 지나면 자동 취소), schedule(정기 진단 HH:MM 목록),
    loss_zone_pct(손실 구간 2/3 매도 기준 수익률), time_stop_days·time_stop_max_return_pct(시간 손절)}."""
    defaults = load_json(DEFAULT_FILE).get("auto_sell", {})
    merged = {**defaults, **load_settings().get("auto_sell", {})}
    schedule = merged.get("schedule", [])
    return {
        "enabled": bool(merged.get("enabled", True)),
        "confirm_timeout_sec": max(30, int(merged.get("confirm_timeout_sec", 300))),
        "schedule": _sort_unique_times(schedule) if isinstance(schedule, list) else [],
        "loss_zone_pct": float(merged.get("loss_zone_pct", -3.0)),
        "time_stop_days": max(1, int(merged.get("time_stop_days", 5))),
        "time_stop_max_return_pct": float(merged.get("time_stop_max_return_pct", 1.0)),
    }


def _merged_block(key: str) -> dict:
    defaults = load_json(DEFAULT_FILE).get(key, {})
    current = load_settings().get(key, {})
    return {**defaults, **(current if isinstance(current, dict) else {})}


def get_exit_policy() -> dict:
    """ATR 기반 청산 정책 (trading/exit_policy.py). settings.json 의 exit_policy 가 기본값을 덮어쓴다."""
    return _merged_block("exit_policy")


def get_scoring_params() -> dict:
    """config/data/scoring_params.json 의 recm_scoring 섹션 (없으면 코드 기본값). Hot-reload 반영."""
    from utils import config_loader

    config_loader.maybe_reload()
    sec = config_loader.sections().get("recm_scoring")
    if sec is not None:
        return dict(sec.values())
    import trading.recm_scoring as rs  # bind 등록

    params = getattr(rs, "PARAMS", None)
    return dict(params.values()) if params is not None else {}


def get_entry_guard() -> dict:
    """공통 진입 필터 기준 (trading/entry_guard.py). settings.json 의 entry_guard 가 기본값을 덮어쓴다."""
    return _merged_block("entry_guard")


def get_safety_guard() -> dict:
    """매매 서킷브레이커 기준 (trading/safety_guard.py). settings.json 의 safety_guard 가 기본값을 덮어쓴다."""
    return _merged_block("safety_guard")


def get_portfolio_risk() -> dict:
    """섹터 과몰입·시황 연동 주식 비중 한도 (trading/portfolio_risk.py)."""
    return _merged_block("portfolio_risk")


def get_expert_review() -> dict:
    """매수·매도 승인 전 AI 전문가 그룹 검토 (trading/expert_review.py)."""
    return _merged_block("expert_review")


def get_position_action() -> dict:
    """watch real anal 수익률 우선 대응 액션 임계값 (trading/position_action.py)."""
    return _merged_block("position_action")


def get_portfolio_advisor() -> dict:
    """watch real 타사 계좌 AI 종합 점검 (trading/portfolio_advisor.py) — 손실 데드라인·쏠림 기준 %."""
    return _merged_block("portfolio_advisor")


def get_event_driven() -> dict:
    """이벤트 일정·뉴스 트래픽 기준 (trading/event_driven_analyzer.py)."""
    return _merged_block("event_driven")


def get_daily_briefing() -> dict:
    """매일 오전 AI 시스템 점검 브리핑 (telegram/daily_reviewer.py) — 시각·주말 포함(weekends)·복기 기간·제안 이력 기간·Gemini 제한."""
    return _merged_block("daily_briefing")


def get_elevate_cycle() -> dict:
    """15분 고도화 승인 사이클 (telegram/elevate_*.py) — interval_min·Gemini 타임아웃·자동 패치 파일 수."""
    defaults = load_json(DEFAULT_FILE).get(
        "elevate_cycle",
        {
            "enabled": False,
            "interval_min": 15,
            "weekends": True,
            "timeout_sec": 90,
            "implement_timeout_sec": 180,
            "max_files": 4,
        },
    )
    merged = {**defaults, **_merged_block("elevate_cycle")}
    interval = max(5, min(60, int(merged.get("interval_min", 15))))
    return {
        **merged,
        "enabled": bool(merged.get("enabled", False)),
        "interval_min": interval,
        "weekends": bool(merged.get("weekends", True)),
        "timeout_sec": max(30, min(300, float(merged.get("timeout_sec", 90)))),
        "implement_timeout_sec": max(60, min(600, float(merged.get("implement_timeout_sec", 180)))),
        "max_files": max(1, min(8, int(merged.get("max_files", 4)))),
    }


def set_elevate_cycle(*, enabled: bool | None = None, interval_min: int | None = None, weekends: bool | None = None) -> dict:
    settings = load_settings()
    block = {**_merged_block("elevate_cycle"), **settings.get("elevate_cycle", {})}
    if enabled is not None:
        block["enabled"] = enabled
    if weekends is not None:
        block["weekends"] = weekends
    if interval_min is not None:
        if not (5 <= interval_min <= 60):
            raise ValueError("interval_min must be 5..60")
        block["interval_min"] = interval_min
    settings["elevate_cycle"] = block
    save_settings(settings)
    return get_elevate_cycle()


def get_kis() -> dict:
    """한국투자증권 OpenAPI (kis/ 패키지) — Rate limit·토큰 캐시 경로 등."""
    return _merged_block("kis")


def get_git_sync_time() -> str:
    """매일 GitHub 자동 업로드 시각 (HH:MM, 주말 포함). git_sync.enabled=false 면 빈 문자열."""
    cfg = _merged_block("git_sync")
    return str(cfg.get("time") or "").strip() if cfg.get("enabled", True) else ""


def get_watch_real_schedule() -> dict[str, list[str]]:
    """장중 타사 계좌 정기 점검 {계좌: [HH:MM, …]} (watch real {계좌} 자동 실행). enabled=false 면 빈 dict."""
    cfg = _merged_block("watch_real_schedule")
    if not cfg.get("enabled", True):
        return {}
    accounts = cfg.get("accounts") or {}
    return {str(name): [str(t).strip() for t in times] for name, times in accounts.items() if isinstance(times, list)}


def get_recm_perf_time() -> str:
    """장 마감 후 recm_log 5·10·20일 수익률 자동 갱신 시각 (HH:MM, 빈 값이면 끔)."""
    defaults = load_json(DEFAULT_FILE)
    return str(load_settings().get("recm_perf_time", defaults.get("recm_perf_time", ""))).strip()


def normalize_hhmm(raw: str) -> str | None:
    """24시간제 HH:MM 검증·정규화 (9:5 -> 09:05). 실패 시 None."""
    raw = str(raw or "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def parse_hhmm_list(raw: str) -> list[str] | None:
    """쉼표·공백 구분 복수 시각 — 정규화·중복 제거·오름차순. 하나라도 잘못되면 None."""
    tokens = [t for t in re.split(r"[\s,]+", str(raw or "").strip()) if t]
    if not tokens:
        return None
    out: list[str] = []
    for token in tokens:
        normalized = normalize_hhmm(token)
        if normalized is None:
            return None
        if normalized not in out:
            out.append(normalized)
    out.sort()
    return out


def _sort_unique_times(times: list) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in times:
        normalized = normalize_hhmm(str(raw))
        if normalized and normalized not in seen:
            seen.add(normalized)
            out.append(normalized)
    out.sort()
    return out


def get_login_renewal() -> dict:
    """키움 토큰 스케줄 갱신 {enabled, time}."""
    defaults = load_json(DEFAULT_FILE).get("login_renewal", {"enabled": True, "time": "08:55"})
    merged = {**defaults, **load_settings().get("login_renewal", {})}
    time_str = normalize_hhmm(str(merged.get("time", "08:55"))) or "08:55"
    return {"enabled": bool(merged.get("enabled", True)), "time": time_str}


def set_login_renewal(*, enabled: bool | None = None, time: str | None = None) -> dict:
    settings = load_settings()
    block = {**get_login_renewal()}
    if enabled is not None:
        block["enabled"] = enabled
    if time is not None:
        normalized = normalize_hhmm(time)
        if normalized is None:
            raise ValueError("invalid time")
        block["time"] = normalized
        block["enabled"] = True
    settings["login_renewal"] = block
    save_settings(settings)
    return get_login_renewal()


def set_nextday_pick_time(which: str, time_str: str) -> dict:
    """which = time | morning_time"""
    normalized = normalize_hhmm(time_str)
    if normalized is None:
        raise ValueError("invalid time")
    settings = load_settings()
    pick = {**get_nextday_pick()}
    pick[which] = normalized
    if which == "time":
        pick["enabled"] = True
    else:
        pick["morning_enabled"] = True
    settings["nextday_pick"] = pick
    save_settings(settings)
    return get_nextday_pick()


def set_auto_sell_schedule(times: list[str]) -> list[str]:
    settings = load_settings()
    sell = {**get_auto_sell_settings(), "schedule": times, "enabled": True}
    settings["auto_sell"] = sell
    save_settings(settings)
    return get_auto_sell_settings()["schedule"]


def set_auto_sell_enabled(enabled: bool) -> dict:
    settings = load_settings()
    settings["auto_sell"] = {**get_auto_sell_settings(), "enabled": enabled}
    save_settings(settings)
    return get_auto_sell_settings()


def add_auto_sell_time(time_str: str) -> tuple[list[str], bool]:
    normalized = normalize_hhmm(time_str)
    if normalized is None:
        raise ValueError("invalid time")
    current = get_auto_sell_settings()["schedule"]
    if normalized in current:
        return current, False
    return set_auto_sell_schedule(_sort_unique_times([*current, normalized])), True


def del_auto_sell_time(time_str: str) -> tuple[list[str], bool]:
    normalized = normalize_hhmm(time_str)
    if normalized is None:
        raise ValueError("invalid time")
    current = get_auto_sell_settings()["schedule"]
    if normalized not in current:
        return current, False
    return set_auto_sell_schedule([t for t in current if t != normalized]), True


def get_watch_real_schedule_full() -> dict:
    """{enabled, accounts: {계좌: [HH:MM]}}."""
    cfg = _merged_block("watch_real_schedule")
    accounts = cfg.get("accounts") or {}
    cleaned = {
        str(name): _sort_unique_times(times)
        for name, times in accounts.items()
        if isinstance(times, list)
    }
    return {"enabled": bool(cfg.get("enabled", True)), "accounts": cleaned}


def set_watch_real_enabled(enabled: bool) -> dict:
    settings = load_settings()
    block = {**get_watch_real_schedule_full(), "enabled": enabled}
    settings["watch_real_schedule"] = block
    save_settings(settings)
    return get_watch_real_schedule_full()


def set_watch_real_account_times(account: str, times: list[str]) -> list[str]:
    account = account.strip()
    if not account:
        raise ValueError("empty account")
    settings = load_settings()
    block = get_watch_real_schedule_full()
    accounts = dict(block["accounts"])
    accounts[account] = times
    block = {**block, "enabled": True, "accounts": accounts}
    settings["watch_real_schedule"] = block
    save_settings(settings)
    return get_watch_real_schedule_full()["accounts"].get(account, [])


def add_watch_real_time(account: str, time_str: str) -> tuple[list[str], bool]:
    normalized = normalize_hhmm(time_str)
    if normalized is None:
        raise ValueError("invalid time")
    block = get_watch_real_schedule_full()
    current = block["accounts"].get(account, [])
    if normalized in current:
        return current, False
    updated = set_watch_real_account_times(account, _sort_unique_times([*current, normalized]))
    return updated, True


def del_watch_real_time(account: str, time_str: str) -> tuple[list[str], bool]:
    normalized = normalize_hhmm(time_str)
    if normalized is None:
        raise ValueError("invalid time")
    block = get_watch_real_schedule_full()
    current = block["accounts"].get(account, [])
    if normalized not in current:
        return current, False
    remaining = [t for t in current if t != normalized]
    if remaining:
        set_watch_real_account_times(account, remaining)
    else:
        settings = load_settings()
        block = get_watch_real_schedule_full()
        accounts = dict(block["accounts"])
        accounts.pop(account, None)
        settings["watch_real_schedule"] = {**block, "accounts": accounts}
        save_settings(settings)
    return get_watch_real_schedule_full()["accounts"].get(account, []), True


def set_recm_perf_time(time_str: str) -> str:
    settings = load_settings()
    if not str(time_str).strip():
        settings["recm_perf_time"] = ""
    else:
        normalized = normalize_hhmm(time_str)
        if normalized is None:
            raise ValueError("invalid time")
        settings["recm_perf_time"] = normalized
    save_settings(settings)
    return get_recm_perf_time()


def set_daily_briefing(*, enabled: bool | None = None, time: str | None = None, weekends: bool | None = None) -> dict:
    settings = load_settings()
    block = {**get_daily_briefing()}
    if enabled is not None:
        block["enabled"] = enabled
    if weekends is not None:
        block["weekends"] = weekends
    if time is not None:
        normalized = normalize_hhmm(time)
        if normalized is None:
            raise ValueError("invalid time")
        block["time"] = normalized
        block["enabled"] = True
    settings["daily_briefing"] = block
    save_settings(settings)
    return get_daily_briefing()


def set_git_sync(*, enabled: bool | None = None, time: str | None = None) -> dict:
    settings = load_settings()
    block = {**_merged_block("git_sync")}
    if enabled is not None:
        block["enabled"] = enabled
    if time is not None:
        normalized = normalize_hhmm(time)
        if normalized is None:
            raise ValueError("invalid time")
        block["time"] = normalized
        block["enabled"] = True
    settings["git_sync"] = block
    save_settings(settings)
    return _merged_block("git_sync")


_SCHEDULE_RESET_KEYS = (
    "login_renewal",
    "nextday_pick",
    "auto_sell",
    "watch_real_schedule",
    "recm_perf_time",
    "daily_briefing",
    "git_sync",
)

_SCHEDULE_PARTIAL_MAP = {
    "renewal": ["login_renewal"],
    "morning": ["nextday_pick"],
    "pick": ["nextday_pick"],
    "sell": ["auto_sell"],
    "real": ["watch_real_schedule"],
    "perf": ["recm_perf_time"],
    "briefing": ["daily_briefing"],
    "gitsync": ["git_sync"],
}


def get_dev_autoreload() -> dict:
    """개발용 소스 변경 자동 재기동 {enabled, poll_sec, settle_sec, syntax_check}. main.py 감독 실행 시에만 동작."""
    defaults = load_json(DEFAULT_FILE).get(
        "dev_autoreload",
        {"enabled": False, "poll_sec": 3, "settle_sec": 8, "syntax_check": True},
    )
    merged = {**defaults, **load_settings().get("dev_autoreload", {})}
    poll = max(2, min(60, int(merged.get("poll_sec", 3))))
    settle = max(3, min(120, int(merged.get("settle_sec", 8))))
    return {
        "enabled": bool(merged.get("enabled", False)),
        "poll_sec": poll,
        "settle_sec": settle,
        "syntax_check": bool(merged.get("syntax_check", True)),
    }


def set_dev_autoreload_enabled(enabled: bool) -> dict:
    settings = load_settings()
    block = {**get_dev_autoreload(), "enabled": enabled}
    settings["dev_autoreload"] = block
    save_settings(settings)
    return get_dev_autoreload()


def reset_schedules(target: str | None = None) -> list[str]:
    """settings-default.json 기준 스케줄 블록 복원. target 생략 시 8종 전체. 복원된 키 목록 반환."""
    defaults = load_json(DEFAULT_FILE)
    settings = load_settings()
    keys: list[str]
    if target is None:
        keys = list(_SCHEDULE_RESET_KEYS)
    else:
        mapped = _SCHEDULE_PARTIAL_MAP.get(target)
        if mapped is None:
            raise KeyError(target)
        keys = mapped
    restored: list[str] = []
    for key in keys:
        if key not in defaults:
            continue
        settings[key] = defaults[key]
        restored.append(key)
    save_settings(settings)
    return restored


def set_nextday_pick_enabled(enabled: bool, key: str = "enabled") -> dict:
    """key = enabled(21:00 내일의 매수 후보) | morning_enabled(09:30 오전 매수 후보)."""
    settings = load_settings()
    settings["nextday_pick"] = {**get_nextday_pick(), key: enabled}
    save_settings(settings)
    return get_nextday_pick()


def get_gdcrs_interval() -> tuple[int, int]:
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE)["gdcrs_interval"]
    interval = settings.get("gdcrs_interval", {})
    short = int(interval.get("short", defaults["short"]))
    long = int(interval.get("long", defaults["long"]))
    return short, long


def set_gdcrs_interval(short_raw: str, long_raw: str) -> tuple[int, int] | None:
    try:
        short = int(short_raw.strip())
        long = int(long_raw.strip())
    except ValueError:
        return None

    if not (1 <= short <= 60 and 1 <= long <= 60):
        return None

    if short >= long:
        return None

    settings = load_settings()
    settings["gdcrs_interval"] = {"short": short, "long": long}
    save_settings(settings)
    return short, long


def _exit_policy_lines() -> list[str]:
    ep, eg = get_exit_policy(), get_entry_guard()
    sell = get_auto_sell_settings()
    return [
        "[자동 청산] (auto list · settings.json exit_policy)",
        f"  보유 전 종목 자동 등록: {'켜짐' if ep.get('cover_all_holdings') else '꺼짐'}",
        f"  손절 = 평단 × (1 − ATR%×{ep.get('stop_atr_mult')}, {ep.get('stop_min_pct')}~{ep.get('stop_max_pct')}%)"
        f" · 하한선(최후 손절) −{ep.get('hard_floor_pct')}% 즉시",
        f"  1차 익절 ATR×{ep.get('tp1_atr_mult')}(최소 {ep.get('tp1_min_pct')}%) 1/3 → 손절 본전+{ep.get('breakeven_pct')}%"
        + (
            f" · 2차(최종) 익절 +{ep.get('final_take_pct')}% 1/3 → 나머지 트레일링"
            if float(ep.get("final_take_pct") or 0) > 0
            else f" · 2차 익절(목표가 또는 ATR×{ep.get('tp2_atr_mult')}) 1/3 → 나머지 트레일링"
        ),
        f"  auto sell: 수익률 −{ep.get('hard_floor_pct')}% 이하 최후 손절 · +{ep.get('final_take_pct')}% 이상 최종 익절 → 전량",
        f"  이탈 {ep.get('confirm_sec')}초 지속 시 매도 · {ep.get('open_guard_until')} 전에는 하한선만",
        f"  정기 매도 진단: {' · '.join(sell.get('schedule') or []) or '꺼짐'}"
        f" · 손실 구간 {sell.get('loss_zone_pct')}% 2/3 · 시간 손절 {sell.get('time_stop_days')}영업일",
        "",
        "[진입 필터] (settings.json entry_guard)",
        f"  {'켜짐' if eg.get('enabled', True) else '꺼짐'}"
        f" · profile {eg.get('profile', 'personal')}"
        f" · 20일 거래대금 코스피 ≥{float(eg.get('min_avg_value_kospi_mil', 1500)) / 100:g}억"
        f" / 코스닥 ≥{float(eg.get('min_avg_value_kosdaq_mil', 500)) / 100:g}억"
        f" · 채점 제외 <{float(eg.get('min_exclude_avg_value_mil', 500)) / 100:g}억",
        f"  {eg.get('start')}~{eg.get('end')}"
        f" · 당일 페이스 ≥{eg.get('min_value_pace')} · 거래량 burst ≥{eg.get('volume_burst_ratio')}배"
        f" · 호가 잔량 ≥ 주문×{eg.get('book_depth_mult')} · 체결강도 ≥{eg.get('min_strength')}"
        f" · VWAP +{eg.get('vwap_max_premium_pct')}% 이내 · 손익비 ≥{eg.get('min_rr')}"
        f" · 손실 매도 후 {eg.get('loss_reentry_days')}영업일 재진입 금지",
        "  · 자동 매수는 차단, 텔레그램 수동 buy 는 경고 후 y/n",
    ]


def format_settings() -> str:
    """settings.json의 모든 설정값을 텔레그램 응답용 문자열로 반환한다."""
    start, end = get_market_hours()
    tpr = get_take_profit_rate()
    slr = get_stop_loss_rate()
    gdcrs_short, gdcrs_long = get_gdcrs_interval()
    jggs_stex = get_jggs_stex_tp()
    trst_dd, trst_min = get_trailing_stop()
    buy_time_sec, buy_time_mode = get_buy_time_settings()
    cooldown_h = get_sell_cooldown_hours()
    max_hold = get_max_holdings()

    slr_display = format_rate(slr)
    if not slr_display.startswith("-"):
        slr_display = f"-{slr_display.lstrip('+')}"

    if jggs_stex == "K":
        jggs_stex_label = "KRX (코스피·코스닥)"
    else:
        jggs_stex_label = "통합 (KRX+NXT)"

    lines = [
        "[1] 현재 설정",
        "",
        "[장 운영 시간] (mkhr)",
        f"  {start} ~ {end}",
        "  · jggs·스탑로스 등 mkhr 안에서만 동작하는 기능에 적용",
        "",
        "[익절·손절] (tpr / slr / start stls)",
        f"  익절: 수익률 +{format_rate(tpr)}% 도달 시 매도",
        f"  손절: 수익률 {slr_display}% 도달 시 매도",
        "  · auto list 자동 청산 종목은 제외 (이중 매도 방지)",
        "",
        "[트레일링 스탑] (trst)",
        f"  ATR 동적 갭(고점 수익 <10% ×1.2 · ≥10% ×1.0 · ≥20% ×0.8, 2~6%) · ATR 모르면 고점 대비 {format_rate(trst_dd)}%",
        f"  · 발동: 1차 익절선(ATR×1.5, 최소 3%) · ATR 모르면 +{format_rate(trst_min)}% · 60초 이탈 확인",
        "  · auto list 자동 청산 종목은 제외 (자동 청산이 트레일링 포함)",
        "",
        *_exit_policy_lines(),
        "",
        "[골든·데드크로스] (gdcrs intv)",
        f"  단기 {gdcrs_short}분봉 / 장기 {gdcrs_long}분봉",
        "",
        "[조건검색] (jggs / cond)",
        f"  거래소 구분: {jggs_stex_label}",
        "  · 변경: config/data/settings.json 의 jggs_stex_tp (K 또는 A)",
        "",
        "[매수 체결 대기] (time)",
    ]
    if buy_time_mode == "off":
        lines.append("  비활성 (time 0 cancel 또는 time 0 market)")
    elif buy_time_mode == "cancel":
        lines.append(
            f"  {buy_time_sec}초 미체결 시 주문 취소 (time {buy_time_sec} cancel)",
        )
    else:
        lines.append(
            f"  {buy_time_sec}초 미체결 시 호가 상향 재주문 → 시장가 (time {buy_time_sec} market)",
        )
    lines.append("  · 설정: time {초} cancel | time {초} market")
    lines.extend(
        [
            "",
            "[매도 후 재매수 쿨다운] (cooldown)",
        ],
    )
    if cooldown_h <= 0:
        lines.append("  제한 없음 (cooldown 0)")
    else:
        h_display = format_rate(cooldown_h) if cooldown_h != int(cooldown_h) else str(int(cooldown_h))
        lines.append(f"  매도 후 {h_display}시간 동안 동일 종목 매수 불가")
    lines.append("  · 설정: cooldown {시간} (예: cooldown 24, cooldown 0)")
    lines.extend(
        [
            "",
            "[보유 종목 수] (mxhold)",
        ],
    )
    if max_hold <= 0:
        lines.append("  제한 없음 (mxhold 0)")
    else:
        lines.append(f"  서로 다른 종목 최대 {max_hold}개까지 보유")
    lines.append("  · 설정: mxhold {개수} (0=제한 없음, 신규 종목 매수에 적용)")
    lines.extend(
        [
            "",
            "[통합 스케줄] (sched · sched list)",
            "  정기 8종 작업·예약 시각은 sched 명령으로 재시작 없이 조회·변경",
            "  · 변경: sched set {대상} {HH:MM} · 추가/삭제: sched add|del sell|real.계좌 {HH:MM}",
        ],
    )
    return "\n".join(lines)
