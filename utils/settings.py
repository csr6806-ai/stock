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


def get_trailing_stop_settings() -> dict:
    """트레일링 스탑 설정 (기본값 폴백 포함)."""
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE).get("trailing_stop", {})
    if not isinstance(defaults, dict):
        defaults = {}
    block = settings.get("trailing_stop", {})
    if not isinstance(block, dict):
        block = {}
    merged = {**defaults, **block}
    try:
        drawdown = float(merged.get("drawdown_pct", 3.5))
    except (TypeError, ValueError):
        drawdown = 3.5
    try:
        min_profit = float(merged.get("min_profit_pct", 5.0))
    except (TypeError, ValueError):
        min_profit = 5.0
    try:
        backoff = max(0.0, float(merged.get("sell_retry_backoff_sec", 10)))
    except (TypeError, ValueError):
        backoff = 10.0
    return {
        "drawdown_pct": drawdown,
        "min_profit_pct": min_profit,
        "enforce_breakeven": bool(merged.get("enforce_breakeven", True)),
        "sell_retry_backoff_sec": backoff,
    }


def get_trailing_stop() -> tuple[float, float]:
    """(고점대비 하락률 %, 최소 발동 수익률 %)."""
    s = get_trailing_stop_settings()
    return s["drawdown_pct"], s["min_profit_pct"]


def set_trailing_stop(drawdown_raw: str, min_profit_raw: str) -> tuple[float, float] | None:
    drawdown = _parse_percent(drawdown_raw)
    min_profit = _parse_percent(min_profit_raw)
    if drawdown is None or min_profit is None:
        return None
    if drawdown <= 0 or min_profit < 0:
        return None

    settings = load_settings()
    current = settings.get("trailing_stop") if isinstance(settings.get("trailing_stop"), dict) else {}
    settings["trailing_stop"] = {
        **current,
        "drawdown_pct": drawdown,
        "min_profit_pct": min_profit,
    }
    save_settings(settings)
    return drawdown, min_profit


def get_buy_time_settings() -> tuple[int, str]:
    """(대기 초, 모드 off|cancel|market). timeout 0 또는 off 이면 비활성.

    레거시 settings(buy_time off) + auto_buy.limit_followup 이면 기본값(market)으로
    지정가 미체결 방치를 막는다. 한 번 보정하면 settings.json 에도 저장한다.
    """
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE).get("buy_time", {})
    block = dict(settings.get("buy_time") or {})
    try:
        sec = int(block.get("timeout_sec", defaults.get("timeout_sec", 20)))
    except (TypeError, ValueError):
        sec = int(defaults.get("timeout_sec", 20) or 20)
    mode = str(block.get("mode", defaults.get("mode", "market"))).lower()
    if sec > 0 and mode in ("cancel", "market"):
        return sec, mode

    # 레거시 off: 지정가 follow-up 이 켜져 있으면 default market 으로 승격
    ab = settings.get("auto_buy") or {}
    ab_defaults = load_json(DEFAULT_FILE).get("auto_buy", {})
    limit_fu = bool(ab.get("limit_followup", ab_defaults.get("limit_followup", True)))
    if not limit_fu:
        return 0, "off"
    try:
        dsec = max(1, int(defaults.get("timeout_sec", 20) or 20))
    except (TypeError, ValueError):
        dsec = 20
    dmode = str(defaults.get("mode", "market") or "market").lower()
    if dmode not in ("cancel", "market"):
        dmode = "market"
    block["timeout_sec"] = dsec
    block["mode"] = dmode
    if "reconcile_min_age_sec" not in block:
        block["reconcile_min_age_sec"] = int(defaults.get("reconcile_min_age_sec", 30) or 30)
    settings["buy_time"] = block
    try:
        save_settings(settings)
    except Exception:
        pass
    return dsec, dmode


def get_sell_followup_settings() -> dict:
    """시장가 매도 미체결 감시·재주문 (trading/sell_followup.py).

    max_steps 는 중단 한도가 아니라 알림·대기 스트레치용 소프트 값이다.
    재추격은 체결·장종료(또는 거래정지)까지 이어진다.

    미체결 재시도 대기는 기본 30초. 예전 빠른 기본값(timeout 5초 · reconcile 8초)은
    30초로 한 번 옮긴다. 직접 바꾼 다른 값은 유지한다.
    """
    settings = load_settings()
    defaults = load_json(DEFAULT_FILE).get("sell_followup", {})
    block = dict(settings.get("sell_followup") or {})
    merged = {**defaults, **block}
    try:
        timeout = max(2.0, float(merged.get("timeout_sec", 30)))
    except (TypeError, ValueError):
        timeout = 30.0
    try:
        max_steps = max(1, int(merged.get("max_steps", 8)))
    except (TypeError, ValueError):
        max_steps = 8
    try:
        reconcile_age = max(0.0, float(merged.get("reconcile_min_age_sec", 30)))
    except (TypeError, ValueError):
        reconcile_age = 30.0
    try:
        cancel_gap = max(0.05, float(merged.get("cancel_gap_sec", 0.15)))
    except (TypeError, ValueError):
        cancel_gap = 0.15

    # 예전 빠른 기본값 → 30초 미체결 재시도
    changed = False
    if "timeout_sec" in block:
        try:
            if abs(float(block.get("timeout_sec") or 0) - 5.0) < 1e-9:
                block["timeout_sec"] = int(defaults.get("timeout_sec", 30) or 30)
                timeout = float(block["timeout_sec"])
                changed = True
        except (TypeError, ValueError):
            pass
    if "reconcile_min_age_sec" in block:
        try:
            if abs(float(block.get("reconcile_min_age_sec") or 0) - 8.0) < 1e-9:
                block["reconcile_min_age_sec"] = float(defaults.get("reconcile_min_age_sec", 30) or 30)
                reconcile_age = float(block["reconcile_min_age_sec"])
                changed = True
        except (TypeError, ValueError):
            pass
    if "max_steps" in block:
        try:
            if int(block.get("max_steps") or 0) < int(defaults.get("max_steps", 8) or 8) and int(
                block.get("max_steps") or 0
            ) <= 5:
                block["max_steps"] = int(defaults.get("max_steps", 8) or 8)
                max_steps = int(block["max_steps"])
                changed = True
        except (TypeError, ValueError):
            pass
    if block and "cancel_gap_sec" not in block:
        block["cancel_gap_sec"] = cancel_gap
        changed = True
    if changed:
        settings["sell_followup"] = {**defaults, **block}
        try:
            save_settings(settings)
        except Exception:
            pass

    return {
        "enabled": bool(merged.get("enabled", True)),
        "timeout_sec": timeout,
        "max_steps": max_steps,
        "reconcile_min_age_sec": reconcile_age,
        "cancel_gap_sec": cancel_gap,
    }


def get_buy_followup_guards() -> dict:
    """미체결 추격 매수 가드 — buy_time + buy_followup 병합.

    하위 호환: max_chase_pct / max_spread_ticks (buy_time) ↔ followup_* 키.
    """
    time_block = _merged_block("buy_time")
    fu = _merged_block("buy_followup")
    block = {**time_block, **fu}
    try:
        max_chase = float(
            block.get("followup_max_chase_pct", block.get("max_chase_pct", 1.2))
        )
    except (TypeError, ValueError):
        max_chase = 1.2
    try:
        max_spread = int(
            block.get("followup_max_spread_ticks", block.get("max_spread_ticks", 3))
        )
    except (TypeError, ValueError):
        max_spread = 3
    try:
        max_steps = max(1, int(block.get("max_followup_steps", 10)))
    except (TypeError, ValueError):
        max_steps = 10
    try:
        max_age = max(0.0, float(block.get("followup_max_age_sec", 300)))
    except (TypeError, ValueError):
        max_age = 300.0
    try:
        min_rr = max(0.0, float(block.get("followup_min_rr", 1.3)))
    except (TypeError, ValueError):
        min_rr = 1.3
    try:
        vwap_prem = max(0.0, float(block.get("followup_vwap_max_premium_pct", 2.5)))
    except (TypeError, ValueError):
        vwap_prem = 2.5
    # entry_guard.min_rr 이 더 높으면 바닥으로 사용
    try:
        eg_rr = float(get_entry_guard().get("min_rr", 0) or 0)
        if eg_rr > min_rr:
            min_rr = eg_rr
    except Exception:
        pass
    return {
        "enabled": bool(block.get("enabled", True)),
        "max_chase_pct": max_chase,
        "followup_max_chase_pct": max_chase,
        "max_spread_ticks": max(0, max_spread),
        "followup_max_spread_ticks": max(0, max_spread),
        "allow_market_fallback": bool(block.get("allow_market_fallback", True)),
        "max_followup_steps": max_steps,
        "followup_max_age_sec": max_age,
        "followup_min_rr": min_rr,
        "followup_vwap_max_premium_pct": vwap_prem,
        "followup_check_vi": bool(block.get("followup_check_vi", True)),
        "followup_fail_closed": bool(block.get("followup_fail_closed", True)),
        "reconcile_min_age_sec": _safe_reconcile_age(block, time_block),
        "followup_snapshot_retry_count": _safe_int(block.get("followup_snapshot_retry_count", 1), 1, 0, 3),
        "followup_snapshot_cache_ttl_sec": _safe_float(block.get("followup_snapshot_cache_ttl_sec", 45), 45.0, 0.0),
        "followup_high_score_min": _safe_float(block.get("followup_high_score_min", 75.0), 75.0, 0.0),
        "followup_bull_chase_bonus_pct": _safe_float(block.get("followup_bull_chase_bonus_pct", 0.4), 0.4, 0.0),
        "followup_max_chase_hard_cap_pct": _safe_float(block.get("followup_max_chase_hard_cap_pct", 2.0), 2.0, 0.0),
        "followup_bull_vwap_bonus_pct": _safe_float(block.get("followup_bull_vwap_bonus_pct", 0.5), 0.5, 0.0),
        "followup_rest_on_max_chase": bool(block.get("followup_rest_on_max_chase", True)),
        "followup_vwap_optional_on_miss": bool(block.get("followup_vwap_optional_on_miss", True)),
    }


def _safe_float(raw, default: float, minimum: float) -> float:
    try:
        return max(minimum, float(raw))
    except (TypeError, ValueError):
        return default


def _safe_int(raw, default: int, minimum: int, maximum: int) -> int:
    try:
        return max(minimum, min(maximum, int(raw)))
    except (TypeError, ValueError):
        return default


def _safe_reconcile_age(block: dict, time_block: dict) -> float:
    try:
        return max(
            0.0,
            float(block.get("reconcile_min_age_sec", time_block.get("reconcile_min_age_sec", 30))),
        )
    except (TypeError, ValueError):
        return 30.0


def set_buy_time_cancel(seconds_raw: str) -> tuple[int, str] | None:
    try:
        sec = int(seconds_raw.strip())
    except ValueError:
        return None
    if sec < 0:
        return None
    settings = load_settings()
    block = dict(settings.get("buy_time") or {})
    if sec == 0:
        block["timeout_sec"] = 0
        block["mode"] = "off"
    else:
        block["timeout_sec"] = sec
        block["mode"] = "cancel"
    settings["buy_time"] = block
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
    block = dict(settings.get("buy_time") or {})
    if sec == 0:
        block["timeout_sec"] = 0
        block["mode"] = "off"
    else:
        block["timeout_sec"] = sec
        block["mode"] = "market"
    settings["buy_time"] = block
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
        "cond_seq": str(merged.get("cond_seq", "0,1,2,3,4,5")),
        "morning_cond_seq": str(merged.get("morning_cond_seq", "") or ""),
        "top_n": max(1, int(merged.get("top_n", 3))),
        "morning_enabled": bool(merged.get("morning_enabled", True)),
        "morning_time": str(merged.get("morning_time", "09:30")),
        "max_scan_stocks": max(1, int(merged.get("max_scan_stocks", 60) or 60)),
        "per_seq_min_quota": max(0, int(merged.get("per_seq_min_quota", 4) or 0)),
        "multi_cond_bonus_per_extra": float(merged.get("multi_cond_bonus_per_extra", 2.0) or 0),
        "multi_cond_bonus_cap": float(merged.get("multi_cond_bonus_cap", 6.0) or 0),
        "morning_history_log_enabled": bool(merged.get("morning_history_log_enabled", True)),
        "morning_continuity_tag_enabled": bool(merged.get("morning_continuity_tag_enabled", True)),
    }


_DEFAULT_AUTO_BUY_COND_SEQ = "0,1,2,3,4"
_LEGACY_AUTO_BUY_COND_SEQS = {"0,1,2", "0 1 2"}


def _canonical_cond_seq(value: object) -> str:
    return ",".join(part for part in str(value or "").replace(",", " ").split() if part)


def _is_legacy_auto_buy_cond_seq(value: object) -> bool:
    raw = str(value or "").strip()
    return raw in _LEGACY_AUTO_BUY_COND_SEQS or _canonical_cond_seq(raw) == "0,1,2"


def get_auto_buy_settings() -> dict:
    """auto buy 설정 {cond_seq, min_score, max_stocks, limit_ticks, gemini_gate…}."""
    defaults = load_json(DEFAULT_FILE).get("auto_buy", {})
    merged = {**defaults, **load_settings().get("auto_buy", {})}
    gate = str(merged.get("gemini_gate", "confirm") or "confirm").strip().lower()
    if gate not in ("off", "advisory", "confirm"):
        gate = "confirm"
    tranche = str(merged.get("tranche_gemini", "confirm") or "off").strip().lower()
    if tranche not in ("off", "advisory", "confirm"):
        tranche = "confirm"
    basket = str(merged.get("basket_gate", "confirm") or "off").strip().lower()
    if basket not in ("off", "advisory", "confirm"):
        basket = "confirm"
    panic_ai = str(merged.get("panic_gemini_action", "soft") or "soft").strip().lower()
    if panic_ai not in ("display", "soft", "strict"):
        panic_ai = "soft"
    buy_timing = str(merged.get("buy_timing", "confirm") or "off").strip().lower()
    if buy_timing not in ("off", "advisory", "confirm"):
        buy_timing = "confirm"
    # 이전 기본값(플래그 1·2 · 누적배율 0.35·0.30)이 settings.json 에 남아 있으면 완화 기본값으로 승격
    raw_ab = (load_settings().get("auto_buy") or {}) if SETTINGS_FILE.exists() else {}
    migrated_ab: dict = {}
    try:
        if "max_soften_flags" in raw_ab and int(raw_ab.get("max_soften_flags")) in (1, 2):
            merged["max_soften_flags"] = 4
            migrated_ab["max_soften_flags"] = 4
    except (TypeError, ValueError):
        pass
    try:
        if "min_combined_scale" in raw_ab and (
            abs(float(raw_ab.get("min_combined_scale")) - 0.35) < 1e-9
            or abs(float(raw_ab.get("min_combined_scale")) - 0.30) < 1e-9
        ):
            merged["min_combined_scale"] = 0.20
            migrated_ab["min_combined_scale"] = 0.20
    except (TypeError, ValueError):
        pass
    if _is_legacy_auto_buy_cond_seq(raw_ab.get("cond_seq")):
        merged["cond_seq"] = _DEFAULT_AUTO_BUY_COND_SEQ
        migrated_ab["cond_seq"] = _DEFAULT_AUTO_BUY_COND_SEQ
    try:
        if "max_deposit_first_tranche_ratio" in raw_ab and abs(
            float(raw_ab.get("max_deposit_first_tranche_ratio")) - 1.0
        ) < 1e-9:
            merged["max_deposit_first_tranche_ratio"] = 1.0 / 3.0
            migrated_ab["max_deposit_first_tranche_ratio"] = 1.0 / 3.0
    except (TypeError, ValueError):
        pass
    if migrated_ab:
        try:
            settings = load_settings()
            block = dict(settings.get("auto_buy") or {})
            block.update(migrated_ab)
            settings["auto_buy"] = block
            save_settings(settings)
        except Exception:
            pass
    scale_in = str(merged.get("scale_in_gemini", "confirm") or "off").strip().lower()
    if scale_in not in ("off", "advisory", "confirm"):
        scale_in = "confirm"
    min_score = int(merged.get("min_score", 50))
    band_max = int(merged.get("gemini_band_max", 64))
    place_above = int(merged.get("auto_place_above", 65))
    if band_max < min_score:
        band_max = min_score
    if place_above <= band_max:
        place_above = band_max + 1
    return {
        "cond_seq": str(merged.get("cond_seq", _DEFAULT_AUTO_BUY_COND_SEQ) or _DEFAULT_AUTO_BUY_COND_SEQ),
        "min_score": min_score,
        "max_stocks": max(1, int(merged.get("max_stocks", 30))),
        "limit_ticks": max(0, int(merged.get("limit_ticks", 2))),
        "panic_mode": get_panic_mode(),
        "gemini_gate": gate,
        "gemini_band_max": band_max,
        "auto_place_above": place_above,
        "panic_gemini_action": panic_ai,
        "tranche_gemini": tranche,
        "basket_gate": basket,
        "buy_concentration_warn_pct": max(1.0, float(merged.get("buy_concentration_warn_pct", 40))),
        "buy_timing": buy_timing,
        "timing_wait_soften": bool(merged.get("timing_wait_soften", True)),
        "scale_in_gemini": scale_in,
        "limit_followup": bool(merged.get("limit_followup", True)),
        # A13–A14
        "sector_crowd_gate": bool(merged.get("sector_crowd_gate", True)),
        "crowd_keep_n": max(1, int(merged.get("crowd_keep_n", 3))),
        "crowd_soften": bool(merged.get("crowd_soften", True)),
        "buy_signal_max_age_sec": max(0, int(merged.get("buy_signal_max_age_sec", 900))),
        "buy_stale_demote": bool(merged.get("buy_stale_demote", True)),
        "buy_stale_scale": max(0.1, min(1.0, float(merged.get("buy_stale_scale", 0.5)))),
        "buy_stale_soften": bool(merged.get("buy_stale_soften", True)),
        "basket_skip_to_half": bool(merged.get("basket_skip_to_half", True)),
        "gemini_reject_soften": bool(merged.get("gemini_reject_soften", True)),
        # AI 분할 HALT → ½배정 (막연한 'N차 이후' 미주문 방지). false 면 기존처럼 SKIP
        "tranche_halt_soften": bool(merged.get("tranche_halt_soften", True)),
        # AI 추매 HALT → ½배정 + 완화 메시지. false 면 기존처럼 SKIP
        "scale_in_halt_soften": bool(merged.get("scale_in_halt_soften", True)),
        # 2·3차: 저장 타겟을 현재 여력 이하로만 하향 재클램프 (상향 금지)
        "target_budget_reclamp": bool(merged.get("target_budget_reclamp", True)),
        # 1R 리스크 균등 포지션 사이징
        "risk_sizing_enabled": bool(merged.get("risk_sizing_enabled", True)),
        "risk_per_trade_pct": max(0.0, float(merged.get("risk_per_trade_pct", 1.0))),
        "risk_sizing_min_scale": max(0.0, min(1.0, float(merged.get("risk_sizing_min_scale", 0.3)))),
        # 1R 사이징에 쓰는 손절폭 상한 (계획 손절이 더 깊어도 이 값으로 클램프)
        "risk_sizing_stop_max_pct": max(
            0.0, float(merged.get("risk_sizing_stop_max_pct", 6.0))
        ),
        # 예산 ≥ 예수금×threshold 이면 최대예수금 모드 — 1차는 타겟의 1/3, 다음 회차는 다음 거래일
        "max_deposit_mode_threshold": max(
            0.0, min(1.0, float(merged.get("max_deposit_mode_threshold", 0.9)))
        ),
        "max_deposit_first_tranche_ratio": max(
            0.0, min(1.0, float(merged.get("max_deposit_first_tranche_ratio", 1.0 / 3.0)))
        ),
        # 복합 완화 상한 · cascade 재배분
        "max_soften_flags": (
            999
            if int(merged.get("max_soften_flags", 4)) < 0
            else max(0, int(merged.get("max_soften_flags", 4)))
        ),
        "min_combined_scale": max(0.0, min(1.0, float(merged.get("min_combined_scale", 0.20)))),
        "soften_hard_skip_score_below": max(
            0.0, float(merged.get("soften_hard_skip_score_below", 72.0))
        ),
        "soften_count_exclude_tags": (
            [str(x).strip() for x in merged.get("soften_count_exclude_tags", ["SECTOR_CROWD"]) if str(x).strip()]
            if isinstance(merged.get("soften_count_exclude_tags", ["SECTOR_CROWD"]), (list, tuple))
            else []
        ),
        "skip_outcome_log_enabled": bool(merged.get("skip_outcome_log_enabled", True)),
        # 플래그 개수·배율 하한에서 제외(배정 배율에는 포함). 기본: Gemini 경계
        "orthogonal_soften_flags": (
            [str(x).strip() for x in merged.get("orthogonal_soften_flags", ["GEMINI_BORDER"]) if str(x).strip()]
            if isinstance(merged.get("orthogonal_soften_flags", ["GEMINI_BORDER"]), (list, tuple))
            else ["GEMINI_BORDER"]
        ),
        "min_order_amount_krw": max(0, int(merged.get("min_order_amount_krw", 100000))),
        "cascade_reallocate_unused": bool(merged.get("cascade_reallocate_unused", True)),
        "tiered_soften_enabled": bool(merged.get("tiered_soften_enabled", True)),
        "soften_tier_mild": float(merged.get("soften_tier_mild", 0.75)),
        "soften_tier_mid": float(merged.get("soften_tier_mid", 0.50)),
        "soften_tier_severe": float(merged.get("soften_tier_severe", 0.25)),
        "gemini_caution_high_score": float(merged.get("gemini_caution_high_score", 75.0)),
        "gemini_reject_mid_score": float(merged.get("gemini_reject_mid_score", 70.0)),
        "stale_mild_ratio_max": float(merged.get("stale_mild_ratio_max", 1.5)),
        "stale_mid_ratio_max": float(merged.get("stale_mid_ratio_max", 2.5)),
        "entry_soft_severe_count": max(1, int(merged.get("entry_soft_severe_count", 3))),
        "entry_soft_drift_mid_ratio": float(merged.get("entry_soft_drift_mid_ratio", 0.7)),
    }


def _deep_merge_dict(base: dict, overlay: dict) -> dict:
    """중첩 dict 는 키 단위로 병합하고, 그 외 값은 overlay 가 덮어쓴다."""
    out = dict(base or {})
    for key, value in (overlay or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge_dict(out[key], value)
        else:
            out[key] = value
    return out


def get_condition_strategy_settings() -> dict:
    """조건식 전략 금액 상한. settings.json 이 없어도 settings-default 기본값으로 폴백."""
    defaults = load_json(DEFAULT_FILE).get("condition_strategy", {})
    if not isinstance(defaults, dict):
        defaults = {}
    current = load_settings().get("condition_strategy", {})
    if not isinstance(current, dict):
        current = {}
    return _deep_merge_dict(defaults, current)


def set_auto_buy_min_score(score: int) -> int:
    """auto buy 종합 점수 매수 하한 (0~100). settings.json 에 저장."""
    value = int(score)
    if not 0 <= value <= 100:
        raise ValueError("min_score 는 0~100")
    settings = load_settings()
    current = settings.get("auto_buy") if isinstance(settings.get("auto_buy"), dict) else {}
    settings["auto_buy"] = {**current, "min_score": value}
    save_settings(settings)
    return get_auto_buy_settings()["min_score"]


AUTO_TRADE_CONFIRM_MODES = ("confirm", "auto")
_AUTO_TRADE_ALIASES = {
    "confirm": "confirm",
    "manual": "confirm",
    "y": "confirm",
    "승인": "confirm",
    "수동": "confirm",
    "auto": "auto",
    "automatic": "auto",
    "자동": "auto",
}


def get_auto_trade_confirm() -> str:
    """실전 계좌 자동매매 승인 정책: confirm(y 승인) | auto(진단 후 즉시 주문). 기본 confirm."""
    cfg = _merged_block("auto_trade")
    raw = str(cfg.get("confirm", "confirm") or "confirm").strip().lower()
    return raw if raw in AUTO_TRADE_CONFIRM_MODES else "confirm"


def set_auto_trade_confirm(mode_raw: str) -> str | None:
    """auto trade confirm|auto. 알 수 없으면 None."""
    key = str(mode_raw or "").strip().lower()
    mode = _AUTO_TRADE_ALIASES.get(key)
    if mode is None:
        return None
    settings = load_settings()
    block = settings.get("auto_trade") if isinstance(settings.get("auto_trade"), dict) else {}
    settings["auto_trade"] = {**block, "confirm": mode}
    save_settings(settings)
    return mode


def require_trade_confirm() -> bool:
    """y 수동 승인이 필요한지. 모의투자는 항상 False · 실전은 auto_trade.confirm=confirm 일 때만 True."""
    from utils import session

    if session.get_trading_mode() != "real":
        return False
    return get_auto_trade_confirm() == "confirm"


def auto_trade_status_text() -> str:
    """텔레그램 안내용 현재 승인 모드."""
    from utils import session
    from utils.account import get_trading_mode_label

    mode = session.get_trading_mode() or "paper"
    setting = get_auto_trade_confirm()
    label = get_trading_mode_label(mode)
    if mode != "real":
        return (
            f"자동매매 승인: 자동 집행 (모의 · y 생략)\n"
            f"* 계좌: {label}\n"
            f"* 설정값 auto_trade.confirm={setting} (실전 전환 시 적용)\n"
            f"> 변경: auto trade auto | auto trade confirm"
        )
    if setting == "auto":
        return (
            f"자동매매 승인: 자동 집행 (실전 · y 생략)\n"
            f"* 계좌: {label}\n"
            f"> 수동 승인으로: auto trade confirm"
        )
    return (
        f"자동매매 승인: 수동 승인 (실전 · y/번호 필요)\n"
        f"* 계좌: {label}\n"
        f"> 자동 집행으로: auto trade auto"
    )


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


def get_realtime_timing() -> dict:
    """실시간 스트림 디바운싱·MTF·데드크로스 선제 청산 (realtime_timing)."""
    block = _merged_block("realtime_timing")
    try:
        block["debounce_sec"] = max(0, int(block.get("debounce_sec", 30)))
    except (TypeError, ValueError):
        block["debounce_sec"] = 30
    block["suppress_reconnect_snapshot"] = bool(block.get("suppress_reconnect_snapshot", True))
    block["mtf_require_daily_align"] = bool(block.get("mtf_require_daily_align", True))
    try:
        block["dead_cross_preempt_ratio"] = max(
            0.0, min(1.0, float(block.get("dead_cross_preempt_ratio", 0.33)))
        )
    except (TypeError, ValueError):
        block["dead_cross_preempt_ratio"] = 0.33
    return block


def get_watch_settings() -> dict:
    """관심종목 설정 {min_score, top_n, gemini_cio, hygiene…}."""
    defaults = load_json(DEFAULT_FILE).get("watchlist", {})
    merged = {**defaults, **load_settings().get("watchlist", {})}
    cio = str(merged.get("gemini_cio", "advisory") or "off").strip().lower()
    if cio not in ("off", "advisory", "rerank"):
        cio = "advisory"
    hygiene = str(merged.get("hygiene", "propose") or "off").strip().lower()
    if hygiene not in ("off", "propose", "auto"):
        hygiene = "propose"
    try:
        stale_days = max(0, int(merged.get("hygiene_stale_days", 14)))
    except (TypeError, ValueError):
        stale_days = 14
    return {
        "min_score": int(merged.get("min_score", 60)),
        "top_n": max(1, int(merged.get("top_n", 3))),
        "gemini_cio": cio,
        "cio_top_n": max(1, int(merged.get("cio_top_n", 5))),
        "hygiene": hygiene,
        "hygiene_max_names": max(5, int(merged.get("hygiene_max_names", 40))),
        "prune_below_score": max(0, int(merged.get("prune_below_score", 40))),
        "hygiene_protect_held": bool(merged.get("hygiene_protect_held", True)),
        "hygiene_protect_gap_queue": bool(merged.get("hygiene_protect_gap_queue", True)),
        "hygiene_stale_days": stale_days,
        "hygiene_fallback_on_ai_error": bool(merged.get("hygiene_fallback_on_ai_error", True)),
    }


def get_us_watch_settings() -> dict:
    """미국 관심종목 설정 {min_score(us watch recm 총점 하한), top_n(상세 표시 종목 수)}."""
    defaults = load_json(DEFAULT_FILE).get("us_watchlist", {})
    merged = {**defaults, **load_settings().get("us_watchlist", {})}
    return {
        "min_score": int(merged.get("min_score", 60)),
        "top_n": max(1, int(merged.get("top_n", 3))),
    }


def get_recmtotal_settings() -> dict:
    """recmtotal Gemini·규칙 타이밍 {gemini_cio… · tape/entry_zone/crowd R13–R15}."""
    defaults = load_json(DEFAULT_FILE).get("recmtotal", {})
    merged = {**defaults, **load_settings().get("recmtotal", {})}
    cio = str(merged.get("gemini_cio", "advisory") or "off").strip().lower()
    if cio not in ("off", "advisory", "rerank"):
        cio = "advisory"
    critique = str(merged.get("component_critique", "advisory") or "off").strip().lower()
    if critique not in ("off", "advisory", "rerank"):
        critique = "advisory"
    timing = str(merged.get("entry_timing", "advisory") or "off").strip().lower()
    if timing not in ("off", "advisory", "rerank"):
        timing = "advisory"
    book = str(merged.get("book_conflict", "advisory") or "off").strip().lower()
    if book not in ("off", "advisory"):
        book = "advisory"
    plan = str(merged.get("plan_rr", "advisory") or "off").strip().lower()
    if plan not in ("off", "advisory"):
        plan = "advisory"
    eg = load_json(DEFAULT_FILE).get("entry_guard", {})
    return {
        "gemini_cio": cio,
        "cio_top_n": max(1, int(merged.get("cio_top_n", 5))),
        "basket_advisory": bool(merged.get("basket_advisory", True)),
        "concentration_warn_pct": max(1.0, float(merged.get("concentration_warn_pct", 40))),
        "component_critique": critique,
        "border_band": max(0, int(merged.get("border_band", 5))),
        "critique_extra_n": max(0, int(merged.get("critique_extra_n", 5))),
        "entry_timing": timing,
        "timing_top_n": max(1, int(merged.get("timing_top_n", 5))),
        "book_conflict": book,
        "plan_rr": plan,
        "plan_top_n": max(1, int(merged.get("plan_top_n", 3))),
        "scale_operability": bool(merged.get("scale_operability", True)),
        "rule_entry_filter": bool(merged.get("rule_entry_filter", True)),
        "chase_gap_pct": max(0.0, float(merged.get("chase_gap_pct", eg.get("gap_pct", 4.0)))),
        "min_plan_rr": max(0.0, float(merged.get("min_plan_rr", eg.get("min_rr", 2.0)))),
        # R10–R15 타이밍
        "live_entry_check": bool(merged.get("live_entry_check", True)),
        "live_check_top_n": max(1, int(merged.get("live_check_top_n", 5))),
        "live_check_max_scan": max(
            max(1, int(merged.get("live_check_top_n", 5))),
            int(merged.get("live_check_max_scan", 16)),
        ),
        "session_act_gate": bool(merged.get("session_act_gate", True)),
        "close_guard_min": max(0, int(merged.get("close_guard_min", 20))),
        "signal_max_age_sec": max(0, int(merged.get("signal_max_age_sec", 900))),
        "stale_demote": bool(merged.get("stale_demote", True)),
        "tape_confirm": bool(merged.get("tape_confirm", True)),
        "tape_min_strength": max(0.0, float(merged.get("tape_min_strength", 95))),
        "tape_close_min_strength": max(
            0.0, float(merged.get("tape_close_min_strength", 105.0))
        ),
        "close_max_vwap_premium_pct": max(
            0.0, float(merged.get("close_max_vwap_premium_pct", 1.5))
        ),
        "tape_fail_closed_intraday": bool(merged.get("tape_fail_closed_intraday", True)),
        "entry_zone_gate": bool(merged.get("entry_zone_gate", True)),
        "entry_zone_below_pct": max(0.0, float(merged.get("entry_zone_below_pct", 3.0))),
        "entry_zone_require_live_intraday": bool(
            merged.get("entry_zone_require_live_intraday", True)
        ),
        "sector_crowd_gate": bool(merged.get("sector_crowd_gate", True)),
        "crowd_keep_n": max(1, int(merged.get("crowd_keep_n", 3))),
        "crowd_keep_n_bull": max(1, int(merged.get("crowd_keep_n_bull", 3))),
        "max_timing_demotes_per_item": max(1, int(merged.get("max_timing_demotes_per_item", 1) or 1)),
        "close_guard_bull_strength_relax": max(
            0.0, float(merged.get("close_guard_bull_strength_relax", 5.0))
        ),
        "close_guard_bull_vwap_bonus_pct": max(
            0.0, float(merged.get("close_guard_bull_vwap_bonus_pct", 0.5))
        ),
        "close_guard_high_score_min": float(merged.get("close_guard_high_score_min", 75.0)),
    }


def get_auto_sell_settings() -> dict:
    """auto sell 설정 {confirm_timeout_sec, schedule, loss_zone…, gemini_action}."""
    defaults = load_json(DEFAULT_FILE).get("auto_sell", {})
    merged = {**defaults, **load_settings().get("auto_sell", {})}
    schedule = merged.get("schedule", [])
    gemini_action = str(merged.get("gemini_action", "soft") or "soft").strip().lower()
    if gemini_action not in ("display", "soft", "strict"):
        gemini_action = "soft"
    sell_rank = str(merged.get("sell_rank", "advisory") or "off").strip().lower()
    if sell_rank not in ("off", "advisory"):
        sell_rank = "advisory"
    return {
        "enabled": bool(merged.get("enabled", True)),
        "confirm_timeout_sec": max(30, int(merged.get("confirm_timeout_sec", 300))),
        "schedule": _sort_unique_times(schedule) if isinstance(schedule, list) else [],
        "loss_zone_pct": float(merged.get("loss_zone_pct", -3.0)),
        "time_stop_days": max(1, int(merged.get("time_stop_days", 5))),
        "time_stop_max_return_pct": float(merged.get("time_stop_max_return_pct", 1.0)),
        "defer_when_closed": bool(merged.get("defer_when_closed", True)),
        "defer_ttl_hours": max(1, int(merged.get("defer_ttl_hours", 18))),
        "defer_rediagnose": bool(merged.get("defer_rediagnose", True)),
        "defer_invalidate_pct": max(0.0, float(merged.get("defer_invalidate_pct", 3.0))),
        "defer_up_invalidate_pct": max(
            0.0,
            float(
                merged["defer_up_invalidate_pct"]
                if "defer_up_invalidate_pct" in merged
                else merged["defer_invalidate_up_pct"]
                if "defer_invalidate_up_pct" in merged
                else merged.get("defer_invalidate_pct", 2.5)
            ),
        ),
        "defer_down_escalate_pct": float(
            merged["defer_down_escalate_pct"]
            if "defer_down_escalate_pct" in merged
            else merged["defer_invalidate_down_pct"]
            if "defer_invalidate_down_pct" in merged
            else -2.0
        ),
        "defer_invalidate_up_pct": max(
            0.0,
            float(
                merged["defer_invalidate_up_pct"]
                if "defer_invalidate_up_pct" in merged
                else merged["defer_up_invalidate_pct"]
                if "defer_up_invalidate_pct" in merged
                else merged.get("defer_invalidate_pct", 2.5)
            ),
        ),
        "defer_invalidate_down_pct": float(
            merged["defer_invalidate_down_pct"]
            if "defer_invalidate_down_pct" in merged
            else merged["defer_down_escalate_pct"]
            if "defer_down_escalate_pct" in merged
            else -2.0
        ),
        "defer_respect_open_guard": bool(merged.get("defer_respect_open_guard", True)),
        "defer_fresh_down_escalate": bool(merged.get("defer_fresh_down_escalate", True)),
        "execute_freshness": bool(merged.get("execute_freshness", True)),
        "execute_freshness_sec": max(0.0, float(merged.get("execute_freshness_sec", 180))),
        "execute_invalidate_pct": max(
            0.0, float(merged.get("execute_invalidate_pct", merged.get("defer_invalidate_pct", 2.5)))
        ),
        "execute_rediagnose": bool(merged.get("execute_rediagnose", False)),
        "soft_exit_escalate_enabled": bool(merged.get("soft_exit_escalate_enabled", True)),
        "gemini_action": gemini_action,
        "sell_rank": sell_rank,
        "urgency_sort": bool(merged.get("urgency_sort", True)),
        # A15 · P0 예산 우회
        "sell_budget_gate": bool(merged.get("sell_budget_gate", True)),
        "sell_budget_pct": max(0.0, float(merged.get("sell_budget_pct", 35))),
        "sell_budget_emergency_bypass": bool(merged.get("sell_budget_emergency_bypass", True)),
        "sell_budget_exempt_max_tier": int(merged.get("sell_budget_exempt_max_tier", 0)),
        "sell_budget_partial_slice": bool(merged.get("sell_budget_partial_slice", True)),
        "sell_budget_min_slice_qty": max(1, int(merged.get("sell_budget_min_slice_qty", 1))),
    }


def _merged_block(key: str) -> dict:
    defaults = load_json(DEFAULT_FILE).get(key, {})
    current = load_settings().get(key, {})
    return {**defaults, **(current if isinstance(current, dict) else {})}


def get_exit_policy() -> dict:
    """ATR 기반 청산 정책 (trading/exit_policy.py). settings.json 의 exit_policy 가 기본값을 덮어쓴다.
    final_take_mode: partial_trail(기본, 2차 1/3+트레일) | full(최종선 잔량 전량)."""
    block = _merged_block("exit_policy")
    mode = str(block.get("final_take_mode") or "partial_trail").strip().lower()
    if mode not in ("partial_trail", "full"):
        mode = "partial_trail"
    block["final_take_mode"] = mode
    try:
        block["tp_confirm_sec"] = max(0.0, float(block.get("tp_confirm_sec", 15)))
    except (TypeError, ValueError):
        block["tp_confirm_sec"] = 15.0
    block["pre_tp1_protect_enabled"] = bool(block.get("pre_tp1_protect_enabled", True))
    try:
        block["pre_tp1_trigger_ratio"] = max(0.0, min(1.0, float(block.get("pre_tp1_trigger_ratio", 0.8))))
    except (TypeError, ValueError):
        block["pre_tp1_trigger_ratio"] = 0.8
    try:
        block["pre_tp1_stop_scale"] = max(0.0, min(1.0, float(block.get("pre_tp1_stop_scale", 0.5))))
    except (TypeError, ValueError):
        block["pre_tp1_stop_scale"] = 0.5
    return block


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


def get_total_score_settings() -> dict:
    """종합 점수 가드 — 약한 본점수 extras 호재 상한 · 차트/수급 극단 괴리 상한.

    settings.json 에 키가 없어도 settings-default 기본값(10 / 35 / 62)으로 폴백.
    """
    block = _merged_block("total_score")
    try:
        extras_cap = max(0, int(block.get("extras_cap_when_weak_core", 10)))
    except (TypeError, ValueError):
        extras_cap = 10
    try:
        div_min = max(0, int(block.get("divergence_min_component", 35)))
    except (TypeError, ValueError):
        div_min = 35
    try:
        div_cap = max(0, int(block.get("divergence_total_cap", 62)))
    except (TypeError, ValueError):
        div_cap = 62
    try:
        soft_band = float(block.get("divergence_soft_band", 10.0))
        if soft_band < 0:
            soft_band = 0.0
    except (TypeError, ValueError):
        soft_band = 0.0
    try:
        pillar_bonus = max(0.0, float(block.get("divergence_strong_pillar_bonus", 6.0)))
    except (TypeError, ValueError):
        pillar_bonus = 6.0
    try:
        pillar_min = float(block.get("divergence_strong_pillar_min", 85.0))
    except (TypeError, ValueError):
        pillar_min = 85.0
    try:
        core_guard = float(block.get("core_guard", 65.0))
    except (TypeError, ValueError):
        core_guard = 65.0
    try:
        sector_factor = float(block.get("sector_guard_factor", 0.5))
    except (TypeError, ValueError):
        sector_factor = 0.5
    return {
        "extras_cap_when_weak_core": extras_cap,
        "divergence_min_component": div_min,
        "divergence_total_cap": div_cap,
        "divergence_soft_band": soft_band,
        "divergence_strong_pillar_bonus": pillar_bonus,
        "divergence_strong_pillar_min": pillar_min,
        "core_guard": core_guard,
        "sector_guard_factor": sector_factor,
        "regime_shadow_enabled": bool(block.get("regime_shadow_enabled", True)),
        "regime_weight_blend_band": block.get("regime_weight_blend_band", 4.0),
    }


def get_trade_review_settings() -> dict:
    """매수 스킵 기회비용 복기 설정. 키가 없으면 기본값."""
    defaults = {
        "skip_audit_enabled": True,
        "skip_audit_path": "logs/buy_skip_audit.jsonl",
        "skip_eval_horizons_days": [1, 3, 5],
        "skip_miss_threshold_pct": 2.0,
        "skip_avoid_threshold_pct": -1.5,
        "skip_min_samples_for_verdict": 5,
        "min_review_samples": 5,
        "trailing_review_days": 14,
        "briefing_followup_days": 3,
    }
    block = _merged_block("trade_review")
    out = {**defaults, **(block if isinstance(block, dict) else {})}
    horizons = out.get("skip_eval_horizons_days") or [1, 3, 5]
    parsed: list[int] = []
    if isinstance(horizons, (list, tuple)):
        for item in horizons:
            try:
                day = int(item)
            except (TypeError, ValueError):
                continue
            if day > 0:
                parsed.append(day)
    out["skip_eval_horizons_days"] = parsed or [1, 3, 5]
    try:
        out["skip_miss_threshold_pct"] = float(out.get("skip_miss_threshold_pct", 2.0))
    except (TypeError, ValueError):
        out["skip_miss_threshold_pct"] = 2.0
    try:
        out["skip_avoid_threshold_pct"] = float(out.get("skip_avoid_threshold_pct", -1.5))
    except (TypeError, ValueError):
        out["skip_avoid_threshold_pct"] = -1.5
    try:
        out["skip_min_samples_for_verdict"] = max(1, int(out.get("skip_min_samples_for_verdict", 5)))
    except (TypeError, ValueError):
        out["skip_min_samples_for_verdict"] = 5
    out["skip_audit_enabled"] = bool(out.get("skip_audit_enabled", True))
    out["skip_audit_path"] = str(out.get("skip_audit_path") or "logs/buy_skip_audit.jsonl")
    return out


def get_market_analysis_params() -> dict:
    """시황 임계값 — scoring_params.json 의 market_analyzer (+ 별칭 market_analysis).

    모듈 상수 fallback: 파일·섹션·키 누락 시 trading.market_analyzer 코드 기본값.
    """
    from utils import config_loader

    config_loader.maybe_reload()
    sec = config_loader.sections().get("market_analyzer")
    if sec is not None:
        return dict(sec.values())
    import trading.market_analyzer as ma  # bind 등록

    params = getattr(ma, "PARAMS", None)
    if params is not None:
        return dict(params.values())
    # 최후: PARAM_KEYS 모듈 상수
    keys = getattr(ma, "PARAM_KEYS", ())
    return {k: getattr(ma, k) for k in keys if hasattr(ma, k)}


def _norm_hhmm(raw, default: str) -> str:
    text = str(raw or "").strip()
    try:
        hour_s, minute_s = text.split(":")[:2]
        hour, minute = int(hour_s), int(minute_s)
    except (TypeError, ValueError):
        return default
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return default
    return f"{hour:02d}:{minute:02d}"


def get_entry_guard() -> dict:
    """공통 진입 필터 기준 (trading/entry_guard.py). settings.json 의 entry_guard 가 기본값을 덮어쓴다."""
    block = _merged_block("entry_guard")
    try:
        block["min_rr"] = max(0.0, float(block.get("min_rr", 2.0)))
    except (TypeError, ValueError):
        block["min_rr"] = 2.0
    block["rr_strict"] = bool(block.get("rr_strict", True))
    block["auto_soften"] = bool(block.get("auto_soften", True))
    try:
        block["rr_hard_min"] = max(0.0, float(block.get("rr_hard_min", 0.8)))
    except (TypeError, ValueError):
        block["rr_hard_min"] = 0.8
    try:
        block["rsi_hard_max"] = float(block.get("rsi_hard_max", 90.0))
    except (TypeError, ValueError):
        block["rsi_hard_max"] = 90.0
    try:
        block["chase_hard_pct"] = float(block.get("chase_hard_pct", 25.0))
    except (TypeError, ValueError):
        block["chase_hard_pct"] = 25.0
    try:
        from utils.trade_costs import roundtrip_cost_pct

        _rr_default = roundtrip_cost_pct(include_slippage=True)
    except Exception:
        _rr_default = 0.3
    try:
        block["rr_cost_buffer_pct"] = max(0.0, float(block.get("rr_cost_buffer_pct", _rr_default)))
    except (TypeError, ValueError):
        block["rr_cost_buffer_pct"] = _rr_default
    try:
        block["rr_max_atr_mult"] = max(0.0, float(block.get("rr_max_atr_mult", 4.0)))
    except (TypeError, ValueError):
        block["rr_max_atr_mult"] = 4.0
    try:
        block["rr_atr_soft_slack_pct"] = max(0.0, float(block.get("rr_atr_soft_slack_pct", 3.0)))
    except (TypeError, ValueError):
        block["rr_atr_soft_slack_pct"] = 3.0
    try:
        soft_slack = float(block["rr_atr_soft_slack_pct"])
        block["rr_atr_hard_slack_pct"] = max(
            soft_slack, float(block.get("rr_atr_hard_slack_pct", 10.0))
        )
    except (TypeError, ValueError):
        block["rr_atr_hard_slack_pct"] = max(float(block.get("rr_atr_soft_slack_pct", 3.0) or 3.0), 10.0)
    try:
        block["rr_near_miss"] = max(0.0, float(block.get("rr_near_miss", 0.2)))
    except (TypeError, ValueError):
        block["rr_near_miss"] = 0.2
    try:
        block["plan_rebuild_atr_mult"] = max(0.0, float(block.get("plan_rebuild_atr_mult", 3.0)))
    except (TypeError, ValueError):
        block["plan_rebuild_atr_mult"] = 3.0
    # 재무·시총·250일 위치 · 신용비율 가드
    block["gap_early_release_enabled"] = bool(block.get("gap_early_release_enabled", True))
    block["gap_early_release_from"] = _norm_hhmm(block.get("gap_early_release_from"), "09:30")
    block["gap_queue_expire"] = _norm_hhmm(block.get("gap_queue_expire"), "11:30")
    block["gap_wait_until"] = _norm_hhmm(block.get("gap_wait_until"), "10:00")
    try:
        block["gap_early_release_min_strength"] = float(block.get("gap_early_release_min_strength", 115.0))
    except (TypeError, ValueError):
        block["gap_early_release_min_strength"] = 115.0
    block["fundamental_guard_enabled"] = bool(block.get("fundamental_guard_enabled", True))
    block["credit_guard_enabled"] = bool(block.get("credit_guard_enabled", True))
    for key, default in (
        ("fundamental_cache_sec", 3600),
        ("min_market_cap_bil", 100.0),
        ("hard_min_market_cap_bil", 30.0),
        ("max_per", 80.0),
        ("block_negative_roe_below", -10.0),
        ("max_pbr", 10.0),
        ("min_roe", 0.0),
        ("pos_250d_high_max_pct", 98.0),
        ("pos_250d_low_min_pct", 5.0),
        ("max_credit_ratio_pct", 7.0),
        ("hard_credit_ratio_pct", 10.0),
    ):
        try:
            if key == "fundamental_cache_sec":
                block[key] = max(0, int(block.get(key, default)))
            else:
                block[key] = float(block.get(key, default))
        except (TypeError, ValueError):
            block[key] = default
    try:
        block["soften_bull_regime_bonus_scale"] = max(
            1.0, min(1.5, float(block.get("soften_bull_regime_bonus_scale", 1.15)))
        )
    except (TypeError, ValueError):
        block["soften_bull_regime_bonus_scale"] = 1.15
    try:
        block["early_max_entries"] = max(0, int(block.get("early_max_entries", 5)))
    except (TypeError, ValueError):
        block["early_max_entries"] = 5
    # 이전 기본값 3이 settings.json 에 남아 있으면 장 초반 한도 5로 승격
    raw_eg = (load_settings().get("entry_guard") or {}) if SETTINGS_FILE.exists() else {}
    try:
        if "early_max_entries" in raw_eg and int(raw_eg.get("early_max_entries")) == 3:
            block["early_max_entries"] = 5
            settings = load_settings()
            eg = dict(settings.get("entry_guard") or {})
            eg["early_max_entries"] = 5
            settings["entry_guard"] = eg
            save_settings(settings)
    except (TypeError, ValueError, OSError):
        block["early_max_entries"] = 5
    return block


def get_safety_guard() -> dict:
    """매매 서킷브레이커 기준 (trading/safety_guard.py). settings.json 의 safety_guard 가 기본값을 덮어쓴다."""
    block = _merged_block("safety_guard")
    try:
        block["warmup_trades"] = max(0, int(block.get("warmup_trades", 2)))
    except (TypeError, ValueError):
        block["warmup_trades"] = 2
    try:
        block["warmup_scale"] = max(0.1, min(1.0, float(block.get("warmup_scale", 0.5))))
    except (TypeError, ValueError):
        block["warmup_scale"] = 0.5
    try:
        block["vi_max_daily_count"] = max(0, int(block.get("vi_max_daily_count", 2)))
    except (TypeError, ValueError):
        block["vi_max_daily_count"] = 2
    try:
        block["vi_fail_closed_surge_pct"] = float(block.get("vi_fail_closed_surge_pct", 10.0))
    except (TypeError, ValueError):
        block["vi_fail_closed_surge_pct"] = 10.0
    # 일일 매수 횟수 한도는 폐지. 예전 기본값 10·20은 0(횟수 제한 없음)으로 맞춘다.
    block["max_daily_buys"] = 0
    raw_sg = (load_settings().get("safety_guard") or {}) if SETTINGS_FILE.exists() else {}
    # 예전 기본값(소속 -2% · 전체 -3%)은 완화된 기본값(-3% · -4%)으로 옮긴다. 직접 바꾼 값은 유지.
    try:
        migrated_sg: dict = {}
        if "index_drop_pct" in raw_sg and abs(float(raw_sg.get("index_drop_pct")) - (-2.0)) < 1e-9:
            block["index_drop_pct"] = -3.0
            migrated_sg["index_drop_pct"] = -3.0
        if "index_drop_any_pct" in raw_sg and abs(float(raw_sg.get("index_drop_any_pct")) - (-3.0)) < 1e-9:
            block["index_drop_any_pct"] = -4.0
            migrated_sg["index_drop_any_pct"] = -4.0
        if migrated_sg:
            settings = load_settings()
            sg = dict(settings.get("safety_guard") or {})
            sg.update(migrated_sg)
            settings["safety_guard"] = sg
            save_settings(settings)
    except (TypeError, ValueError, OSError):
        pass
    try:
        if "max_daily_buys" in raw_sg and int(raw_sg.get("max_daily_buys")) in (10, 20):
            settings = load_settings()
            sg = dict(settings.get("safety_guard") or {})
            sg["max_daily_buys"] = 0
            settings["safety_guard"] = sg
            save_settings(settings)
    except (TypeError, ValueError, OSError):
        block["max_daily_buys"] = 0
    return block


def get_pick_filter() -> dict:
    """장전/장후 추천 보유·섹터·이벤트·시황 필터 (trading/nextday_pick.py)."""
    block = _merged_block("pick_filter")
    block["exclude_held_in_pick"] = bool(block.get("exclude_held_in_pick", True))
    block["respect_sector_cap"] = bool(block.get("respect_sector_cap", True))
    block["event_calendar_enabled"] = bool(block.get("event_calendar_enabled", True))
    try:
        block["event_high_impact_top_n_cap"] = max(0, int(block.get("event_high_impact_top_n_cap", 2)))
    except (TypeError, ValueError):
        block["event_high_impact_top_n_cap"] = 2
    try:
        block["bear_regime_score_bonus"] = max(0, int(block.get("bear_regime_score_bonus", 10)))
    except (TypeError, ValueError):
        block["bear_regime_score_bonus"] = 10
    try:
        block["bear_regime_top_n_cap"] = max(0, int(block.get("bear_regime_top_n_cap", 2)))
    except (TypeError, ValueError):
        block["bear_regime_top_n_cap"] = 2
    return block


def get_portfolio_risk() -> dict:
    """섹터 과몰입·시황 연동 주식 비중 한도 (trading/portfolio_risk.py)."""
    block = _merged_block("portfolio_risk")
    for key, default in (
        ("equity_bull_pct", 100.0),
        ("equity_neutral_pct", 70.0),
        ("equity_bear_pct", 85.0),
        ("equity_panic_pct", 50.0),
    ):
        try:
            block[key] = max(0.0, min(100.0, float(block.get(key, default))))
        except (TypeError, ValueError):
            block[key] = default
    # 레거시 기본(Bear 주식 최대 30% = 현금 70% 강제)은 약세장 매수를 과도하게 막아
    # settings.json 에 옛 값이 남아 있어도 완화 기본값으로 승격한다. 의도적으로 다른 값을 쓰면 유지.
    migrated: dict[str, float] = {}
    if abs(float(block["equity_bear_pct"]) - 30.0) < 1e-9:
        block["equity_bear_pct"] = 85.0
        migrated["equity_bear_pct"] = 85.0
    raw_pr = (load_settings().get("portfolio_risk") or {}) if SETTINGS_FILE.exists() else {}
    if "equity_panic_pct" not in raw_pr:
        block["equity_panic_pct"] = float(block.get("equity_panic_pct", 50.0))
        migrated["equity_panic_pct"] = block["equity_panic_pct"]
    if migrated:
        try:
            settings = load_settings()
            pr = dict(settings.get("portfolio_risk") or {})
            pr.update(migrated)
            settings["portfolio_risk"] = pr
            save_settings(settings)
        except Exception:
            pass
    try:
        block["rebalance_min_score_diff"] = max(0, int(block.get("rebalance_min_score_diff", 10)))
    except (TypeError, ValueError):
        block["rebalance_min_score_diff"] = 10
    try:
        block["rebalance_min_excess_pct"] = max(0.0, float(block.get("rebalance_min_excess_pct", 2.0)))
    except (TypeError, ValueError):
        block["rebalance_min_excess_pct"] = 2.0
    block["rebalance_enabled"] = bool(block.get("rebalance_enabled", True))
    try:
        block["rebalance_cost_score_mult"] = max(
            0.0, float(block.get("rebalance_cost_score_mult", 10.0))
        )
    except (TypeError, ValueError):
        block["rebalance_cost_score_mult"] = 10.0
    block["rebalance_block_same_sector_swap"] = bool(
        block.get("rebalance_block_same_sector_swap", True)
    )
    block["rebalance_sector_excess_enabled"] = bool(
        block.get("rebalance_sector_excess_enabled", True)
    )
    block["include_external_accounts"] = bool(block.get("include_external_accounts", True))
    # 섹터 과노출(종목 수·비중)은 기본 키움만 — 타사(한투·삼증) 제외
    block["sector_include_external"] = bool(block.get("sector_include_external", False))
    try:
        block["sector_max_count"] = int(block.get("sector_max_count", 3))
    except (TypeError, ValueError):
        block["sector_max_count"] = 3
    try:
        block["sector_soft_count"] = int(block.get("sector_soft_count", 2))
    except (TypeError, ValueError):
        block["sector_soft_count"] = 2
    try:
        block["sector_soft_scale"] = max(0.1, min(1.0, float(block.get("sector_soft_scale", 0.7))))
    except (TypeError, ValueError):
        block["sector_soft_scale"] = 0.7
    raw_pr_soft = (load_settings().get("portfolio_risk") or {}) if SETTINGS_FILE.exists() else {}
    try:
        if "sector_soft_scale" in raw_pr_soft and abs(float(raw_pr_soft.get("sector_soft_scale")) - 0.6) < 1e-9:
            block["sector_soft_scale"] = 0.7
            settings = load_settings()
            pr = dict(settings.get("portfolio_risk") or {})
            pr["sector_soft_scale"] = 0.7
            settings["portfolio_risk"] = pr
            save_settings(settings)
    except Exception:
        pass
    try:
        block["sector_count_enforce_above_pct"] = max(
            0.0, float(block.get("sector_count_enforce_above_pct", 15.0))
        )
    except (TypeError, ValueError):
        block["sector_count_enforce_above_pct"] = 15.0
    try:
        block["rebalance_min_sell_krw"] = max(0.0, float(block.get("rebalance_min_sell_krw", 100000)))
    except (TypeError, ValueError):
        block["rebalance_min_sell_krw"] = 100000.0
    scope = block.get("external_accounts_scope", ["한투", "삼증"])
    if not isinstance(scope, list) or not scope:
        scope = ["한투", "삼증"]
    block["external_accounts_scope"] = [str(x).strip() for x in scope if str(x).strip()]
    try:
        block["external_cache_ttl_sec"] = max(0, int(block.get("external_cache_ttl_sec", 180)))
    except (TypeError, ValueError):
        block["external_cache_ttl_sec"] = 180
    fail_mode = str(block.get("external_fail_mode") or "kiwoom_only").strip().lower()
    if fail_mode not in ("kiwoom_only",):
        fail_mode = "kiwoom_only"
    block["external_fail_mode"] = fail_mode
    return block


def get_expert_review() -> dict:
    """매수·매도 승인 전 AI 전문가 그룹 검토 (trading/expert_review.py)."""
    return _merged_block("expert_review")


def get_position_action() -> dict:
    """watch real anal 수익률 우선 대응 액션 임계값 (trading/position_action.py)."""
    return _merged_block("position_action")


def get_portfolio_advisor() -> dict:
    """watch real 타사 계좌 AI 종합 점검 (trading/portfolio_advisor.py) — 손실 데드라인·쏠림 기준 %."""
    block = _merged_block("portfolio_advisor")
    for key, allowed, default in (
        ("soft_exit_rank", ("off", "advisory"), "advisory"),
        ("action_tension", ("off", "advisory"), "advisory"),
        ("winner_ladder", ("off", "advisory"), "advisory"),
    ):
        v = str(block.get(key, default) or "off").strip().lower()
        block[key] = v if v in allowed else default
    try:
        block["winner_ladder_min_pct"] = float(block.get("winner_ladder_min_pct", 8))
    except (TypeError, ValueError):
        block["winner_ladder_min_pct"] = 8.0
    block["soft_exit_rule_seed"] = bool(block.get("soft_exit_rule_seed", True))
    block["soft_exit_urgency_sort"] = bool(block.get("soft_exit_urgency_sort", True))
    block["soft_exit_ack_state"] = bool(block.get("soft_exit_ack_state", True))
    try:
        block["soft_exit_suppress_hours"] = max(0, int(block.get("soft_exit_suppress_hours", 24)))
    except (TypeError, ValueError):
        block["soft_exit_suppress_hours"] = 24
    # WR13 테이프 · WR14 near-close / 장외
    block["soft_exit_tape_confirm"] = bool(block.get("soft_exit_tape_confirm", True))
    block["soft_exit_tape_fail_open"] = bool(block.get("soft_exit_tape_fail_open", False))
    try:
        block["soft_exit_volume_burst_ratio"] = float(block.get("soft_exit_volume_burst_ratio", 1.2))
    except (TypeError, ValueError):
        block["soft_exit_volume_burst_ratio"] = 1.2
    try:
        block["soft_exit_min_change_pct"] = float(block.get("soft_exit_min_change_pct", 0.8))
    except (TypeError, ValueError):
        block["soft_exit_min_change_pct"] = 0.8
    raw_nc = str(block.get("soft_exit_near_close_from", "14:40") or "14:40")
    block["soft_exit_near_close_from"] = raw_nc
    try:
        block["soft_exit_near_close_extra_sec"] = max(0, int(block.get("soft_exit_near_close_extra_sec", 600)))
    except (TypeError, ValueError):
        block["soft_exit_near_close_extra_sec"] = 600
    closed = str(block.get("soft_exit_when_closed", "off") or "off").strip().lower()
    block["soft_exit_when_closed"] = closed if closed in ("off", "advisory") else "off"
    # WR15 freshness · WR16 escalate
    block["soft_exit_freshness"] = bool(block.get("soft_exit_freshness", True))
    block["soft_exit_freshness_fail_open"] = bool(block.get("soft_exit_freshness_fail_open", True))
    try:
        block["soft_exit_invalidate_pct"] = float(block.get("soft_exit_invalidate_pct", 3.0))
    except (TypeError, ValueError):
        block["soft_exit_invalidate_pct"] = 3.0
    try:
        block["soft_exit_max_age_sec"] = max(0, int(block.get("soft_exit_max_age_sec", 900)))
    except (TypeError, ValueError):
        block["soft_exit_max_age_sec"] = 900
    block["soft_exit_escalate_enabled"] = bool(block.get("soft_exit_escalate_enabled", True))
    try:
        block["soft_exit_escalate_after"] = max(1, int(block.get("soft_exit_escalate_after", 1)))
    except (TypeError, ValueError):
        block["soft_exit_escalate_after"] = 1
    try:
        block["soft_exit_worsen_pct"] = float(block.get("soft_exit_worsen_pct", 1.0))
    except (TypeError, ValueError):
        block["soft_exit_worsen_pct"] = 1.0
    try:
        block["soft_exit_reoffer_cooldown_min"] = max(0, int(block.get("soft_exit_reoffer_cooldown_min", 30)))
    except (TypeError, ValueError):
        block["soft_exit_reoffer_cooldown_min"] = 30
    try:
        block["soft_exit_critical_cooldown_min"] = max(0, int(block.get("soft_exit_critical_cooldown_min", 10)))
    except (TypeError, ValueError):
        block["soft_exit_critical_cooldown_min"] = 10
    # WR18 size · WR19 budget · WR20 score gate
    block["soft_exit_size_hint"] = bool(block.get("soft_exit_size_hint", True))
    try:
        block["soft_exit_stage_boost"] = float(block.get("soft_exit_stage_boost", 0.25))
    except (TypeError, ValueError):
        block["soft_exit_stage_boost"] = 0.25
    block["soft_exit_budget_gate"] = bool(block.get("soft_exit_budget_gate", True))
    try:
        block["soft_exit_budget_weight_pct"] = float(block.get("soft_exit_budget_weight_pct", 35))
    except (TypeError, ValueError):
        block["soft_exit_budget_weight_pct"] = 35.0
    # auto_sell.sell_budget_exempt_max_tier 와 동일 원칙: 긴급 손절은 예산 상한 예외
    block["soft_exit_budget_exempt_critical"] = bool(block.get("soft_exit_budget_exempt_critical", True))
    block["soft_exit_score_gate"] = bool(block.get("soft_exit_score_gate", True))
    return block


def get_event_driven() -> dict:
    """이벤트 일정·뉴스 트래픽 기준 (trading/event_driven_analyzer.py)."""
    return _merged_block("event_driven")


def get_daily_briefing() -> dict:
    """매일 오전 AI 시스템 점검 브리핑 (telegram/daily_reviewer.py) — 시각·주말·auto_fix·복기 기간·Gemini 제한."""
    defaults = {
        "enabled": True,
        "time": "10:45",
        "weekends": True,
        "auto_fix": True,
        "review_days": 30,
        "history_days": 14,
        "changelog_days": 30,
        "changelog_max_entries": 15,
        "timeout_sec": 90,
        "total_timeout_sec": 240,
        "thinking_level": "medium",
    }
    file_defaults = load_json(DEFAULT_FILE).get("daily_briefing", {})
    merged = {**defaults, **file_defaults, **_merged_block("daily_briefing")}
    return {
        **merged,
        "enabled": bool(merged.get("enabled", True)),
        "weekends": bool(merged.get("weekends", True)),
        "auto_fix": bool(merged.get("auto_fix", True)),
        "time": str(merged.get("time") or "10:45").strip(),
    }


def get_drive_apply() -> dict:
    """텔레그램 드라이브적용 — Drive 폴더·패치 파일 수·git push."""
    defaults = load_json(DEFAULT_FILE).get(
        "drive_apply",
        {
            "folder_id": "1altw8Xoh-NFBBrO7n1mwcN_diSg77GpO",
            "max_files": 8,
            "implement_timeout_sec": 180,
            "git_push": True,
        },
    )
    merged = {**defaults, **_merged_block("drive_apply")}
    folder = str(merged.get("folder_id") or defaults.get("folder_id") or "").strip()
    return {
        "folder_id": folder or "1altw8Xoh-NFBBrO7n1mwcN_diSg77GpO",
        "max_files": max(1, min(12, int(merged.get("max_files", 8)))),
        "implement_timeout_sec": max(60, int(merged.get("implement_timeout_sec", 180))),
        "git_push": bool(merged.get("git_push", True)),
    }


def get_elevate_cycle() -> dict:
    """고도화 승인 사이클 (telegram/elevate_*.py) — interval_min(기본 10)·Gemini 타임아웃·자동 패치 파일 수."""
    defaults = load_json(DEFAULT_FILE).get(
        "elevate_cycle",
        {
            "enabled": False,
            "interval_min": 10,
            "weekends": True,
            "timeout_sec": 90,
            "implement_timeout_sec": 180,
            "max_files": 4,
        },
    )
    merged = {**defaults, **_merged_block("elevate_cycle")}
    interval = max(5, min(60, int(merged.get("interval_min", 10))))
    lane_mode = str(merged.get("lane_mode", "trading")).strip().lower()
    if lane_mode not in ("trading", "system", "alternate"):
        lane_mode = "trading"
    return {
        **merged,
        "enabled": bool(merged.get("enabled", False)),
        "lane_mode": lane_mode,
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
    """한국투자증권 OpenAPI (kis/ 패키지) — Rate limit·토큰 캐시·자동 갱신 등."""
    defaults = {
        "enabled": False,
        "default_mode": "paper",
        "auto_renewal": True,
        "renewal_mode": "last",
        "real_rps": 15.0,
        "paper_rps": 1.8,
        "token_reissue_buffer_sec": 3600,
        "min_token_issue_interval_sec": 65,
        "enforce_entry_guard": True,
        "enforce_portfolio_risk": True,
        "guard_fail_closed": True,
    }
    file_defaults = load_json(DEFAULT_FILE).get("kis", {})
    block = {**defaults, **file_defaults, **_merged_block("kis")}
    renewal_mode = str(block.get("renewal_mode") or "last").strip().lower()
    if renewal_mode not in ("last", "paper", "real"):
        renewal_mode = "last"
    default_mode = str(block.get("default_mode") or "paper").strip().lower()
    if default_mode not in ("paper", "real"):
        default_mode = "paper"
    block["enabled"] = bool(block.get("enabled", False))
    block["auto_renewal"] = bool(block.get("auto_renewal", True))
    block["renewal_mode"] = renewal_mode
    block["default_mode"] = default_mode
    block["enforce_entry_guard"] = bool(block.get("enforce_entry_guard", True))
    block["enforce_portfolio_risk"] = bool(block.get("enforce_portfolio_risk", True))
    block["guard_fail_closed"] = bool(block.get("guard_fail_closed", True))
    try:
        block["kis_max_order_drift_pct"] = max(0.0, float(block.get("kis_max_order_drift_pct", 1.5)))
    except (TypeError, ValueError):
        block["kis_max_order_drift_pct"] = 1.5
    block["kis_risk_sizing_enabled"] = bool(block.get("kis_risk_sizing_enabled", True))
    try:
        block["kis_min_order_amount_krw"] = max(10_000, int(block.get("kis_min_order_amount_krw", 100_000)))
    except (TypeError, ValueError):
        block["kis_min_order_amount_krw"] = 100_000
    block["kis_skip_audit_enabled"] = bool(block.get("kis_skip_audit_enabled", True))
    return block


def get_git_sync_time() -> str:
    """매일 GitHub 자동 업로드 시각 (HH:MM, 주말 포함). git_sync.enabled=false 면 빈 문자열."""
    cfg = _merged_block("git_sync")
    return str(cfg.get("time") or "").strip() if cfg.get("enabled", True) else ""


def get_watch_real_schedule() -> dict[str, list[str]]:
    """타사 계좌 정기 점검 {계좌: [HH:MM, …]} (하위호환). enabled=false 면 빈 dict."""
    cfg = _merged_block("watch_real_schedule")
    if not cfg.get("enabled", True):
        return {}
    accounts = cfg.get("accounts") or {}
    return {str(name): [str(t).strip() for t in times] for name, times in accounts.items() if isinstance(times, list)}


def _normalize_watch_real_mode(raw: object, default: str = "eval") -> str:
    mode = str(raw or default).strip().lower()
    return mode if mode in ("eval", "anal") else default


def get_watch_real_jobs() -> list[tuple[str, str, str]]:
    """[(계좌, HH:MM, mode)] mode=eval|anal. account_modes > 전역 mode > eval."""
    full = get_watch_real_schedule_full()
    if not full.get("enabled"):
        return []
    default_mode = _normalize_watch_real_mode(full.get("mode"), "eval")
    account_modes = full.get("account_modes") or {}
    jobs: list[tuple[str, str, str]] = []
    for name, times in (full.get("accounts") or {}).items():
        mode = _normalize_watch_real_mode(account_modes.get(name), default_mode)
        for t in times:
            jobs.append((str(name), str(t), mode))
    return jobs


def get_auto_position_advisor() -> dict:
    """키움 auto 보유 Gemini 장중 리뷰 {enabled, schedule, timeout…}."""
    defaults = load_json(DEFAULT_FILE).get("auto_position_advisor", {})
    merged = {**defaults, **load_settings().get("auto_position_advisor", {})}
    schedule = merged.get("schedule", [])
    return {
        "enabled": bool(merged.get("enabled", True)),
        "schedule": _sort_unique_times(schedule) if isinstance(schedule, list) else [],
        "timeout_sec": max(15, int(merged.get("timeout_sec", 60))),
        "total_timeout_sec": max(30, int(merged.get("total_timeout_sec", 150))),
        "thinking_level": str(merged.get("thinking_level", "low") or "low"),
    }


def get_watch_real_log() -> dict:
    """타사 계좌 복기 로그 {intraday/advisor/pulse jsonl · score_delta · eod_digest}."""
    defaults = load_json(DEFAULT_FILE).get("watch_real_log", {})
    merged = {**defaults, **load_settings().get("watch_real_log", {})}
    eod_time = str(merged.get("eod_digest_time", "15:40") or "").strip()
    if eod_time and normalize_hhmm(eod_time) is None:
        eod_time = "15:40"
    elif eod_time:
        eod_time = normalize_hhmm(eod_time) or "15:40"
    return {
        "intraday_jsonl": bool(merged.get("intraday_jsonl", True)),
        "advisor_jsonl": bool(merged.get("advisor_jsonl", True)),
        "pulse_jsonl": bool(merged.get("pulse_jsonl", True)),
        "score_delta_log": max(0, int(merged.get("score_delta_log", 5))),
        "eod_digest": bool(merged.get("eod_digest", True)),
        "eod_digest_time": eod_time,
    }


def get_recm_perf_time() -> str:
    """장 마감 후 recm_log 5·10·20일 수익률 자동 갱신 시각 (HH:MM, 빈 값이면 끔)."""
    defaults = load_json(DEFAULT_FILE)
    return str(load_settings().get("recm_perf_time", defaults.get("recm_perf_time", ""))).strip()


def get_recm_backtest_settings() -> dict:
    """recm bt 세후 비용·가상 손절·표본 가드 (trading/recm_backtest.py)."""
    block = _merged_block("recm_backtest")
    block["apply_trade_costs"] = bool(block.get("apply_trade_costs", True))
    block["include_slippage"] = bool(block.get("include_slippage", True))
    try:
        block["stop_loss_pct"] = float(block.get("stop_loss_pct", -5.0))
    except (TypeError, ValueError):
        block["stop_loss_pct"] = -5.0
    try:
        block["min_bucket_samples"] = max(1, int(block.get("min_bucket_samples", 5)))
    except (TypeError, ValueError):
        block["min_bucket_samples"] = 5
    try:
        block["min_ic_samples"] = max(1, int(block.get("min_ic_samples", 15)))
    except (TypeError, ValueError):
        block["min_ic_samples"] = 15
    try:
        block["mfe_capture_min_mfe_pct"] = max(0.0, float(block.get("mfe_capture_min_mfe_pct", 1.0)))
    except (TypeError, ValueError):
        block["mfe_capture_min_mfe_pct"] = 1.0
    block["include_60_band"] = bool(block.get("include_60_band", True))
    try:
        block["whipsaw_warn_rate_pct"] = max(0.0, float(block.get("whipsaw_warn_rate_pct", 35.0)))
    except (TypeError, ValueError):
        block["whipsaw_warn_rate_pct"] = 35.0
    raw_sweep = block.get("stop_sweep_candidates_pct", [-3.0, -5.0, -7.0, -8.0, None])
    cleaned: list = []
    if isinstance(raw_sweep, (list, tuple)):
        for item in raw_sweep:
            if item is None:
                cleaned.append(None)
                continue
            try:
                value = float(item)
            except (TypeError, ValueError):
                continue
            if value != value:
                continue
            cleaned.append(value)
    if not cleaned:
        cleaned = [-3.0, -5.0, -7.0, -8.0, None]
    block["stop_sweep_candidates_pct"] = cleaned
    return block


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


# 레거시 기본: 08:15~15:15 매시 :15 → 09:10~15:00 30분 간격으로 승격
# 09:00 회차는 진입 허용(09:10) 전이라 후보가 전부 미주문된다.
_LEGACY_AUTO_BUY_SCHEDULE = [
    "08:15", "09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15",
]
_PREV_DEFAULT_AUTO_BUY_SCHEDULE_30M = [
    "09:00", "09:30", "10:00", "10:30", "11:00", "11:30",
    "12:00", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00",
]
_DEFAULT_AUTO_BUY_SCHEDULE_30M = [
    "09:10", "09:30", "10:00", "10:30", "11:00", "11:30",
    "12:00", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00",
]


def get_auto_buy_schedule() -> dict:
    """정기 auto buy {enabled, schedule, budget, cond_seq, news}.

    budget=0 이면 실행 시 D+2 추정예수금 전액(최대 예수금)을 쓴다.
    레거시 기본 3천만(30_000_000)은 0으로 승격한다.
    레거시 매시 :15 스케줄과 진입 전 09:00 기본 회차는 09:10 시작 30분 간격으로 승격한다.
    """
    defaults = load_json(DEFAULT_FILE).get("auto_buy_schedule", {})
    merged = {**defaults, **load_settings().get("auto_buy_schedule", {})}
    schedule = merged.get("schedule", [])
    try:
        budget = int(merged.get("budget", 0) or 0)
    except (TypeError, ValueError):
        budget = 0
    persist: dict | None = None
    if budget == 30_000_000:
        budget = 0
        persist = {"budget": 0}
    raw_sched = (load_settings().get("auto_buy_schedule") or {}) if SETTINGS_FILE.exists() else {}
    if _is_legacy_auto_buy_cond_seq(raw_sched.get("cond_seq")):
        merged["cond_seq"] = _DEFAULT_AUTO_BUY_COND_SEQ
        persist = {**(persist or {}), "cond_seq": _DEFAULT_AUTO_BUY_COND_SEQ}
    # 사용자가 손대지 않은 구 기본(:15 매시)만 새 기본(30분)으로 승격
    if isinstance(schedule, list):
        sorted_sched = _sort_unique_times(schedule)
        if sorted_sched in (_LEGACY_AUTO_BUY_SCHEDULE, _PREV_DEFAULT_AUTO_BUY_SCHEDULE_30M):
            schedule = list(_DEFAULT_AUTO_BUY_SCHEDULE_30M)
            persist = {**(persist or {}), "schedule": list(schedule)}
    if persist:
        try:
            settings = load_settings()
            block = dict(settings.get("auto_buy_schedule") or {})
            block.update(persist)
            settings["auto_buy_schedule"] = block
            save_settings(settings)
        except Exception:
            pass
    return {
        "enabled": bool(merged.get("enabled", True)),
        "schedule": _sort_unique_times(schedule) if isinstance(schedule, list) else [],
        # 0 = 최대 예수금 · 양수면 고정 예산(최소 1만원)
        "budget": 0 if budget <= 0 else max(10_000, budget),
        "cond_seq": str(merged.get("cond_seq", _DEFAULT_AUTO_BUY_COND_SEQ) or _DEFAULT_AUTO_BUY_COND_SEQ).strip(),
        "news": bool(merged.get("news", False)),
    }


def set_auto_buy_schedule(times: list[str]) -> list[str]:
    settings = load_settings()
    block = {**get_auto_buy_schedule(), "schedule": times, "enabled": True}
    settings["auto_buy_schedule"] = block
    save_settings(settings)
    return get_auto_buy_schedule()["schedule"]


def set_auto_buy_schedule_enabled(enabled: bool) -> dict:
    settings = load_settings()
    settings["auto_buy_schedule"] = {**get_auto_buy_schedule(), "enabled": enabled}
    save_settings(settings)
    return get_auto_buy_schedule()


def add_auto_buy_schedule_time(time_str: str) -> tuple[list[str], bool]:
    normalized = normalize_hhmm(time_str)
    if normalized is None:
        raise ValueError("invalid time")
    current = get_auto_buy_schedule()["schedule"]
    if normalized in current:
        return current, False
    return set_auto_buy_schedule(_sort_unique_times([*current, normalized])), True


def del_auto_buy_schedule_time(time_str: str) -> tuple[list[str], bool]:
    normalized = normalize_hhmm(time_str)
    if normalized is None:
        raise ValueError("invalid time")
    current = get_auto_buy_schedule()["schedule"]
    if normalized not in current:
        return current, False
    return set_auto_buy_schedule([t for t in current if t != normalized]), True


def get_watch_real_schedule_full() -> dict:
    """{enabled, mode, account_modes, accounts: {계좌: [HH:MM]}}."""
    cfg = _merged_block("watch_real_schedule")
    accounts = cfg.get("accounts") or {}
    cleaned = {
        str(name): _sort_unique_times(times)
        for name, times in accounts.items()
        if isinstance(times, list)
    }
    raw_modes = cfg.get("account_modes") or {}
    account_modes = {
        str(name): _normalize_watch_real_mode(mode)
        for name, mode in raw_modes.items()
        if str(name).strip()
    } if isinstance(raw_modes, dict) else {}
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "mode": _normalize_watch_real_mode(cfg.get("mode"), "eval"),
        "account_modes": account_modes,
        "accounts": cleaned,
    }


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


def set_watch_real_mode(mode: str) -> str:
    """전역 watch_real_schedule.mode (eval|anal)."""
    normalized = _normalize_watch_real_mode(mode, "eval")
    settings = load_settings()
    block = {**get_watch_real_schedule_full(), "mode": normalized}
    settings["watch_real_schedule"] = block
    save_settings(settings)
    return get_watch_real_schedule_full()["mode"]


def set_watch_real_account_mode(account: str, mode: str) -> str:
    """계좌별 mode (account_modes). 빈 mode 면 해당 계좌 키 제거(전역 mode 따름)."""
    account = account.strip()
    if not account:
        raise ValueError("empty account")
    settings = load_settings()
    block = get_watch_real_schedule_full()
    modes = dict(block.get("account_modes") or {})
    raw = str(mode or "").strip()
    if not raw:
        modes.pop(account, None)
    else:
        modes[account] = _normalize_watch_real_mode(raw, "eval")
    block = {**block, "account_modes": modes}
    settings["watch_real_schedule"] = block
    save_settings(settings)
    full = get_watch_real_schedule_full()
    return full["account_modes"].get(account) or full["mode"]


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


def set_daily_briefing(
    *,
    enabled: bool | None = None,
    time: str | None = None,
    weekends: bool | None = None,
    auto_fix: bool | None = None,
) -> dict:
    settings = load_settings()
    block = {**get_daily_briefing()}
    if enabled is not None:
        block["enabled"] = enabled
    if weekends is not None:
        block["weekends"] = weekends
    if auto_fix is not None:
        block["auto_fix"] = auto_fix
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
    "auto_buy_schedule",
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
    "buy": ["auto_buy_schedule"],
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
            (
                f" · 2차(최종) 익절 +{ep.get('final_take_pct')}%"
                + (
                    " 전량 (final_take_mode=full)"
                    if ep.get("final_take_mode") == "full"
                    else " 1/3 → 나머지 트레일링"
                )
            )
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
        "  · 유동성·당일 페이스는 참고만 하고 매수를 막지 않음"
        " · 자동 매수는 시간·Panic·스프레드 등 hard 사유만 차단하고, soft 미달은 ½배정 통과"
        " · 텔레그램 수동 buy 는 경고 후 y/n",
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
