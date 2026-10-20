import json
from pathlib import Path

SETTINGS_DIR = Path(__file__).resolve().parent.parent / "config" / "data"
DEFAULT_FILE = SETTINGS_DIR / "settings-default.json"
SETTINGS_FILE = SETTINGS_DIR / "settings.json"


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: Path, data: dict) -> None:
    SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def load_settings() -> dict:
    if not SETTINGS_FILE.exists():
        defaults = _load_json(DEFAULT_FILE)
        _save_json(SETTINGS_FILE, defaults)
        return defaults.copy()
    return _load_json(SETTINGS_FILE)


def save_settings(settings: dict) -> None:
    _save_json(SETTINGS_FILE, settings)


def get_default_market_hours() -> tuple[str, str]:
    hours = _load_json(DEFAULT_FILE)["market_hours"]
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
    defaults = _load_json(DEFAULT_FILE)
    return float(settings.get("take_profit_rate", defaults["take_profit_rate"]))


def get_stop_loss_rate() -> float:
    settings = load_settings()
    defaults = _load_json(DEFAULT_FILE)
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
    defaults = _load_json(DEFAULT_FILE)
    tp = str(settings.get("jggs_stex_tp", defaults.get("jggs_stex_tp", "A"))).upper()
    return tp if tp in ("K", "A") else "A"


def get_trailing_stop() -> tuple[float, float]:
    """(고점대비 하락률 %, 최소 발동 수익률 %)."""
    settings = load_settings()
    defaults = _load_json(DEFAULT_FILE).get("trailing_stop", {})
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
    defaults = _load_json(DEFAULT_FILE).get("buy_time", {})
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
    defaults = _load_json(DEFAULT_FILE)
    return float(
        settings.get(
            "sell_cooldown_hours",
            defaults.get("sell_cooldown_hours", 0),
        ),
    )


def get_max_holdings() -> int:
    settings = load_settings()
    defaults = _load_json(DEFAULT_FILE)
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
    defaults = _load_json(DEFAULT_FILE).get("nextday_pick", {})
    current = load_settings().get("nextday_pick", {})
    merged = {**defaults, **current}
    return {
        "enabled": bool(merged.get("enabled", True)),
        "time": str(merged.get("time", "21:00")),
        "cond_seq": str(merged.get("cond_seq", "1")),
        "top_n": max(1, int(merged.get("top_n", 3))),
        "morning_enabled": bool(merged.get("morning_enabled", True)),
        "morning_time": str(merged.get("morning_time", "09:30")),
    }


def get_auto_buy_settings() -> dict:
    """auto buy 설정 {cond_seq, min_score(recmtotal 총점 하한), max_stocks, limit_ticks(현재가 +N틱 지정가)}."""
    defaults = _load_json(DEFAULT_FILE).get("auto_buy", {})
    merged = {**defaults, **load_settings().get("auto_buy", {})}
    return {
        "cond_seq": str(merged.get("cond_seq", "1")),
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
    defaults = _load_json(DEFAULT_FILE).get("auto_buy", {})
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
    defaults = _load_json(DEFAULT_FILE).get("watchlist", {})
    merged = {**defaults, **load_settings().get("watchlist", {})}
    return {
        "min_score": int(merged.get("min_score", 60)),
        "top_n": max(1, int(merged.get("top_n", 3))),
    }


def get_us_watch_settings() -> dict:
    """미국 관심종목 설정 {min_score(us watch recm 총점 하한), top_n(상세 표시 종목 수)}."""
    defaults = _load_json(DEFAULT_FILE).get("us_watchlist", {})
    merged = {**defaults, **load_settings().get("us_watchlist", {})}
    return {
        "min_score": int(merged.get("min_score", 60)),
        "top_n": max(1, int(merged.get("top_n", 3))),
    }


def get_auto_sell_settings() -> dict:
    """auto sell 설정 {confirm_timeout_sec(매도 승인 대기 시간, 지나면 자동 취소), schedule(정기 진단 HH:MM 목록),
    loss_zone_pct(손실 구간 2/3 매도 기준 수익률), time_stop_days·time_stop_max_return_pct(시간 손절)}."""
    defaults = _load_json(DEFAULT_FILE).get("auto_sell", {})
    merged = {**defaults, **load_settings().get("auto_sell", {})}
    schedule = merged.get("schedule", [])
    return {
        "confirm_timeout_sec": max(30, int(merged.get("confirm_timeout_sec", 300))),
        "schedule": [str(t) for t in schedule] if isinstance(schedule, list) else [],
        "loss_zone_pct": float(merged.get("loss_zone_pct", -3.0)),
        "time_stop_days": max(1, int(merged.get("time_stop_days", 5))),
        "time_stop_max_return_pct": float(merged.get("time_stop_max_return_pct", 1.0)),
    }


def _merged_block(key: str) -> dict:
    defaults = _load_json(DEFAULT_FILE).get(key, {})
    current = load_settings().get(key, {})
    return {**defaults, **(current if isinstance(current, dict) else {})}


def get_exit_policy() -> dict:
    """ATR 기반 청산 정책 (trading/exit_policy.py). settings.json 의 exit_policy 가 기본값을 덮어쓴다."""
    return _merged_block("exit_policy")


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
    defaults = _load_json(DEFAULT_FILE)
    return str(load_settings().get("recm_perf_time", defaults.get("recm_perf_time", ""))).strip()


def set_nextday_pick_enabled(enabled: bool, key: str = "enabled") -> dict:
    """key = enabled(21:00 내일의 매수 후보) | morning_enabled(09:30 오전 매수 후보)."""
    settings = load_settings()
    settings["nextday_pick"] = {**get_nextday_pick(), key: enabled}
    save_settings(settings)
    return get_nextday_pick()


def get_gdcrs_interval() -> tuple[int, int]:
    settings = load_settings()
    defaults = _load_json(DEFAULT_FILE)["gdcrs_interval"]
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
        "🛡️ 자동 청산 (auto list · settings.json exit_policy)",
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
        "🚦 진입 필터 (settings.json entry_guard)",
        f"  {'켜짐' if eg.get('enabled', True) else '꺼짐'} · {eg.get('start')}~{eg.get('end')}"
        f" · 체결강도 ≥{eg.get('min_strength')} · VWAP +{eg.get('vwap_max_premium_pct')}% 이내"
        f" · 손익비 ≥{eg.get('min_rr')} · 손실 매도 후 {eg.get('loss_reentry_days')}영업일 재진입 금지",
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
        "📋 현재 설정",
        "",
        "⏰ 장 운영 시간 (mkhr)",
        f"  {start} ~ {end}",
        "  · jggs·스탑로스 등 mkhr 안에서만 동작하는 기능에 적용",
        "",
        "💰 익절·손절 (tpr / slr / start stls)",
        f"  익절: 수익률 +{format_rate(tpr)}% 도달 시 매도",
        f"  손절: 수익률 {slr_display}% 도달 시 매도",
        "  · auto list 자동 청산 종목은 제외 (이중 매도 방지)",
        "",
        "📉 트레일링 스탑 (trst)",
        f"  ATR 동적 갭(고점 수익 <10% ×1.2 · ≥10% ×1.0 · ≥20% ×0.8, 2~6%) · ATR 모르면 고점 대비 {format_rate(trst_dd)}%",
        f"  · 발동: 1차 익절선(ATR×1.5, 최소 3%) · ATR 모르면 +{format_rate(trst_min)}% · 60초 이탈 확인",
        "  · auto list 자동 청산 종목은 제외 (자동 청산이 트레일링 포함)",
        "",
        *_exit_policy_lines(),
        "",
        "📈 골든·데드크로스 (gdcrs intv)",
        f"  단기 {gdcrs_short}분봉 / 장기 {gdcrs_long}분봉",
        "",
        "🔍 조건검색 (jggs / cond)",
        f"  거래소 구분: {jggs_stex_label}",
        "  · 변경: config/data/settings.json 의 jggs_stex_tp (K 또는 A)",
        "",
        "⏱️ 매수 체결 대기 (time)",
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
            "🧊 매도 후 재매수 쿨다운 (cooldown)",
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
            "📦 보유 종목 수 (mxhold)",
        ],
    )
    if max_hold <= 0:
        lines.append("  제한 없음 (mxhold 0)")
    else:
        lines.append(f"  서로 다른 종목 최대 {max_hold}개까지 보유")
    lines.append("  · 설정: mxhold {개수} (0=제한 없음, 신규 종목 매수에 적용)")
    return "\n".join(lines)
