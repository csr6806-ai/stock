"""recmtotal 규칙 고도화 — R7~R15 (유동성·추매·진입 · live·테이프·진입밴드·세션·섹터과밀·TTL).

주문 없음. 소프트 재순위·태그·signal_log 판정만.
"""

from __future__ import annotations

from datetime import datetime

from utils.settings import get_entry_guard, get_recmtotal_settings

LOG = "[recmtotal-rules]"


def avg_value20(item) -> float:
    """20일 평균 거래대금(백만원, 장중 잠정치 제외). auto_buy._avg_value20 과 동일."""
    data = getattr(item, "data", None)
    if data is None:
        return 0.0
    values = [d.value for d in data.investor if not d.provisional][:20]
    return sum(values) / len(values) if values else 0.0


def sort_ranked(items: list) -> list:
    """총점 → 수급 → 유동성 내림차순."""
    return sorted(
        items,
        key=lambda i: (i.total, i.sd.total, avg_value20(i)),
        reverse=True,
    )


def apply_scale_operability(result) -> None:
    """보유 추매 blocked/locked → 매수불가 태그 · soft demote."""
    cfg = get_recmtotal_settings()
    if not cfg.get("scale_operability", True):
        return
    notes = dict(getattr(result, "rule_notes", None) or {})
    n_block = 0
    for i in result.ranked:
        scale = getattr(i.chart, "scale_in", None)
        if scale is None or not getattr(scale, "held", False):
            continue
        if getattr(scale, "can_buy", True):
            continue
        code = i.chart.code
        label = getattr(scale, "label", None) or "추매 차단"
        reason = getattr(scale, "reason", "") or ""
        tag = f"매수불가 — {label}"
        if reason:
            tag += f" ({reason[:40]})"
        notes[code] = f"{notes[code]} · {tag}".strip(" ·") if notes.get(code) else tag
        i.log_action = "buy_block"
        i.log_note = tag[:80]
        n_block += 1
    result.rule_notes = notes
    if n_block:
        result.ranked = _soft_demote(result.ranked, notes)
        prev = result.rule_summary or ""
        bit = f"추매불가 {n_block}"
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit


def apply_rule_entry_filters(result) -> None:
    """계획 RR·추격 이격 규칙 태그 (Gemini 전)."""
    cfg = get_recmtotal_settings()
    if not cfg.get("rule_entry_filter", True):
        return
    eg = get_entry_guard()
    min_rr = float(cfg.get("min_plan_rr", eg.get("min_rr", 1.5)))
    chase_gap = _chase_gap_limit(cfg, eg)
    notes = dict(getattr(result, "rule_notes", None) or {})
    n_chase = n_weak = n_plan = 0
    for i in result.ranked:
        code = i.chart.code
        plan = getattr(i.chart, "plan", None) or {}
        metrics = getattr(i.chart, "metrics", None) or {}
        tags: list[str] = []
        rr = float(plan.get("rr") or 0)
        low_reward = bool(plan.get("low_reward"))
        gap = float(metrics.get("gap_ma20") or 0)
        if low_reward or (plan.get("stop") and plan.get("target") and rr < min_rr):
            tags.append(f"WEAK_RR(rr={rr:.1f})")
            n_weak += 1
        if not plan.get("stop") or not plan.get("target"):
            tags.append("PLAN_FAIL")
            n_plan += 1
        elif plan.get("entry") and plan.get("stop") and plan.get("target"):
            # entry_guard.check_plan 과 같은 취지: 목표가 현재 논리 검사(종가≈진입 가정)
            close = float(metrics.get("close") or plan.get("entry") or 0)
            stop = float(plan["stop"])
            target = float(plan["target"])
            if close > 0 and stop > 0 and close > stop:
                live_rr = (target - close) / (close - stop)
                if live_rr < min_rr or target <= close:
                    if "WEAK_RR" not in " ".join(tags):
                        tags.append(f"PLAN_FAIL(live_rr={live_rr:.1f})")
                        n_plan += 1
        if gap >= chase_gap:
            tags.append(f"CHASE(gap_ma20={gap:+.1f}%)")
            n_chase += 1
        if not tags:
            if not getattr(i, "log_action", ""):
                from utils.settings import get_auto_buy_settings

                min_score = get_auto_buy_settings()["min_score"]
                if i.total >= min_score:
                    i.log_action = "buy_ok"
                    i.log_note = f"총점 {i.total}≥{min_score}"
                else:
                    i.log_action = "observe"
                    i.log_note = f"총점 {i.total}<{min_score}"
            continue
        tag = " · ".join(tags)
        notes[code] = f"{notes[code]} · {tag}".strip(" ·") if notes.get(code) else tag
        if getattr(i, "log_action", "") != "buy_block":
            i.log_action = "buy_block" if ("WEAK_RR" in tag or "PLAN_FAIL" in tag or "CHASE" in tag) else "observe"
            i.log_note = tag[:80]
    result.rule_notes = notes
    bits = []
    if n_chase:
        bits.append(f"CHASE {n_chase}")
    if n_weak:
        bits.append(f"WEAK_RR {n_weak}")
    if n_plan:
        bits.append(f"PLAN_FAIL {n_plan}")
    if bits:
        result.ranked = _soft_demote(result.ranked, notes)
        prev = result.rule_summary or ""
        bit = " · ".join(bits)
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit


# 페널티 클수록 뒤로 (매수불가 > 계획실패 > 약한 RR > 추격·live·세션·테이프·과밀)
_DEMOTE_WEIGHT = (
    ("매수불가", 40),
    ("BELOW_STOP", 35),
    ("PLAN_FAIL", 30),
    ("WEAK_RR", 20),
    ("CHASE_LIVE", 18),
    ("PREMIUM", 16),
    ("TAPE_WAIT", 14),
    ("TAPE_NO_DATA", 14),
    ("DIP_WAIT", 13),
    ("ZONE_HIGH", 13),
    ("ZONE_NO_LIVE", 13),
    ("NO_ACT", 12),
    ("GAP_WAIT", 11),
    ("CROWD", 10),
    ("CHASE", 10),
    ("CLOSE_VWAP_CHASE", 12),
    ("CLOSE_GUARD", 9),
    ("LIVE_SCAN_CAP", 9),
    ("STALE", 8),
)


def _chase_gap_limit(cfg: dict, eg: dict) -> float:
    return float(cfg.get("chase_gap_pct", eg.get("gap_pct", 4.0)))


def _normalize_regime(label: str) -> str:
    text = str(label or "").strip().upper()
    if not text:
        return ""
    if "PANIC" in text:
        return "PANIC"
    if "BULL" in text:
        return "BULL"
    if "BEAR" in text:
        return "BEAR"
    if text in ("SIDEWAYS", "NEUTRAL"):
        return "SIDEWAYS"
    return text


def _result_regime(result) -> str:
    raw = None
    if isinstance(result, dict):
        raw = result.get("regime")
        regimes = result.get("regimes") or {}
    else:
        getter = getattr(result, "get", None)
        if callable(getter):
            try:
                raw = getter("regime")
            except Exception:
                raw = None
        if not raw:
            raw = getattr(result, "regime", None)
        regimes = getattr(result, "regimes", None) or {}
    if raw:
        return _normalize_regime(str(raw))
    states = []
    for status in (regimes or {}).values():
        states.append(str(getattr(status, "state", "") or "").upper())
    joined = " ".join(states)
    if "PANIC" in joined:
        return "PANIC"
    if "BULL" in joined:
        return "BULL"
    if "BEAR" in joined:
        return "BEAR"
    if states:
        return "SIDEWAYS"
    return ""


def _timing_demote_cap(cfg: dict) -> int:
    try:
        cap = int(cfg.get("max_timing_demotes_per_item", 1))
    except (TypeError, ValueError):
        cap = 1
    return cap if cap > 0 else 1


def _close_guard_limits(cfg: dict, *, regime: str, score: float) -> tuple[float, float]:
    tape_min = float(cfg.get("tape_min_strength", 95))
    base_str = float(cfg.get("tape_close_min_strength", 105.0))
    base_vwap = float(cfg.get("close_max_vwap_premium_pct", 1.5))
    try:
        high_min = float(cfg.get("close_guard_high_score_min", 75.0))
    except (TypeError, ValueError):
        high_min = 75.0
    bull_hi = (regime or "").upper() == "BULL" and float(score) >= high_min
    if bull_hi:
        try:
            relax = float(cfg.get("close_guard_bull_strength_relax", 5.0))
        except (TypeError, ValueError):
            relax = 5.0
        try:
            bonus = float(cfg.get("close_guard_bull_vwap_bonus_pct", 0.5))
        except (TypeError, ValueError):
            bonus = 0.5
        return max(tape_min, base_str - relax), base_vwap + bonus
    return max(tape_min, base_str), base_vwap


def _note_penalty(note: str) -> int:
    pen = 0
    for token, weight in _DEMOTE_WEIGHT:
        if token in (note or ""):
            pen = max(pen, weight)
    return pen


def _soft_demote(ranked: list, notes: dict[str, str], result=None) -> list:
    frozen = getattr(result, "_timing_frozen_notes", None) if result is not None else None
    counts = getattr(result, "_timing_demote_count", None) if result is not None else None
    cap = getattr(result, "_timing_demote_cap", None) if result is not None else None
    last = getattr(result, "_timing_last_notes", None) if result is not None else None
    timing = isinstance(frozen, dict) and isinstance(counts, dict) and bool(cap)
    baseline = last if isinstance(last, dict) else {}

    def key(i):
        code = i.chart.code
        note = notes.get(code, "")
        if timing and code in frozen:
            note = frozen[code]
        return (_note_penalty(note), -i.total, -i.sd.total, -avg_value20(i))

    ranked = sorted(ranked, key=key)
    if timing:
        for i in ranked:
            code = i.chart.code
            note = notes.get(code, "")
            if code in frozen or note == baseline.get(code, ""):
                continue
            if _note_penalty(note) <= 0:
                continue
            counts[code] = int(counts.get(code, 0)) + 1
            if counts[code] >= int(cap):
                frozen[code] = note
        result._timing_last_notes = dict(notes)
    return ranked


def _append_note(notes: dict[str, str], code: str, tag: str) -> None:
    notes[code] = f"{notes[code]} · {tag}".strip(" ·") if notes.get(code) else tag


def _parse_quote(info: dict) -> tuple[int, float | None]:
    """(현재가, 등락률%)."""

    def to_int(raw) -> int:
        text = str(raw or "").replace(",", "").strip().lstrip("+-")
        try:
            return int(float(text)) if text else 0
        except ValueError:
            return 0

    def to_float(raw) -> float | None:
        text = str(raw or "").replace(",", "").strip().lstrip("+")
        try:
            return float(text) if text else None
        except ValueError:
            return None

    return to_int(info.get("cur_prc")), to_float(info.get("flu_rt"))


def apply_live_entry_check(result, host: str | None = None) -> None:
    """R12: 리포트 직전 live 시세로 plan premium·당일 추격 재검증.

    통과 후보가 live_check_top_n 개를 채울 때까지 live_check_max_scan 위까지
    동적 백필 스캔한다. 스캔 밖·미검증 후순위는 LIVE_SCAN_CAP 으로 표시·관망.
    """
    cfg = get_recmtotal_settings()
    if not cfg.get("live_entry_check", True):
        return
    if not host:
        print(f"{LOG} live: host 없음 — skip", flush=True)
        return
    eg = get_entry_guard()
    prem_cap = float(eg.get("plan_max_premium_pct", 2.0))
    max_chg = float(eg.get("max_change_pct", 8.0))
    chase_gap = _chase_gap_limit(cfg, eg)
    target_pass = max(1, int(cfg.get("live_check_top_n", 5)))
    max_scan = max(target_pass, int(cfg.get("live_check_max_scan", 16)))
    from utils.settings import get_auto_buy_settings

    min_score = get_auto_buy_settings()["min_score"]
    notes = dict(getattr(result, "rule_notes", None) or {})
    quotes = dict(getattr(result, "live_quotes", None) or {})
    n_block = n_skip = 0
    scanned = 0
    passed = 0
    checked_codes: set[str] = set()

    for i in result.ranked:
        if scanned >= max_scan or passed >= target_pass:
            break
        if i.total < min_score:
            continue
        # 규칙 필터 등 이미 하드 제외 — 스캔 카운트·호가 조회 생략
        if getattr(i, "log_action", "") == "buy_block":
            continue
        scanned += 1
        code = i.chart.code
        checked_codes.add(code)
        try:
            from api.ka10001 import fn_ka10001

            info = fn_ka10001(host, code)
            live, flu = _parse_quote(info if isinstance(info, dict) else {})
        except Exception as exc:
            print(f"{LOG} live quote {code}: {exc}", flush=True)
            live, flu = 0, None
        if live <= 0:
            _append_note(notes, code, "LIVE_SKIP")
            n_skip += 1
            continue
        quotes[code] = live
        plan = getattr(i.chart, "plan", None) or {}
        entry = float(plan.get("entry") or 0)
        metrics = getattr(i.chart, "metrics", None) or {}
        tags: list[str] = []
        if entry > 0:
            prem = (live / entry - 1.0) * 100.0
            if prem > prem_cap:
                tags.append(f"PREMIUM({prem:+.1f}%>+{prem_cap:g}%)")
        if flu is not None and flu >= max_chg:
            tags.append(f"CHASE_LIVE(등락{flu:+.1f}%≥+{max_chg:g}%)")
        # 일봉 MA20 갭이 이미 높고 live가 close 이상이면 추격 강화
        gap_ma = float(metrics.get("gap_ma20") or 0)
        close = float(metrics.get("close") or 0)
        if gap_ma >= chase_gap and close > 0 and live >= close:
            tags.append(f"CHASE_LIVE(gap_ma20={gap_ma:+.1f}%·live≥close)")
        if tags:
            tag = " · ".join(tags)
            _append_note(notes, code, tag)
            i.log_action = "buy_block"
            i.log_note = tag[:80]
            n_block += 1
        else:
            stamp = f"live={live:,}"
            if flu is not None:
                stamp += f"({flu:+.1f}%)"
            _append_note(notes, code, stamp)
            if not getattr(i, "log_action", ""):
                i.log_action = "buy_ok"
                i.log_note = stamp
            passed += 1

    # 스캔 밖·목표 통과 후 남은 후보 — 무검증 진입 방지
    n_cap = 0
    for i in result.ranked:
        code = i.chart.code
        if code in checked_codes:
            continue
        if i.total < min_score:
            continue
        if getattr(i, "log_action", "") == "buy_block":
            continue
        _append_note(notes, code, "LIVE_SCAN_CAP")
        if getattr(i, "log_action", "") == "buy_ok":
            i.log_action = "observe"
            i.log_note = "LIVE_SCAN_CAP"
        n_cap += 1

    result.live_quotes = quotes
    result.rule_notes = notes
    result.live_scanned = scanned
    result.live_passed = passed
    if n_block or n_cap:
        result.ranked = _soft_demote(result.ranked, notes)
    bits = []
    if n_block:
        bits.append(f"LIVE차단 {n_block}")
    if n_skip:
        bits.append(f"LIVE스킵 {n_skip}")
    if scanned or passed:
        bits.append(f"LIVE스캔 {scanned}/{max_scan}·통과 {passed}/{target_pass}")
    if n_cap:
        bits.append(f"LIVE캡 {n_cap}")
    if bits:
        prev = result.rule_summary or ""
        bit = " · ".join(bits)
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit


def session_act_phase(now: datetime | None = None, eg: dict | None = None) -> str:
    """R11: closed | gap_wait | early | active | close_guard."""
    from utils.market_hours import is_market_open

    eg = eg or get_entry_guard()
    now = now or datetime.now()
    if not is_market_open():
        return "closed"

    def _hm(hhmm: str) -> tuple[int, int]:
        h, m = str(hhmm).split(":")
        return int(h), int(m)

    def _before(hhmm: str) -> bool:
        try:
            return (now.hour, now.minute) < _hm(hhmm)
        except ValueError:
            return False

    start = str(eg.get("start", "09:10") or "09:10")
    end = str(eg.get("end", "15:30") or "15:30")
    # entry_guard 매수 허용창 밖
    if _before(start) or not _before(end):
        if _before(start) and _before(str(eg.get("gap_wait_until", "10:00") or "10:00")):
            return "gap_wait"
        return "closed"
    if _before(str(eg.get("gap_wait_until", "10:00") or "10:00")):
        return "gap_wait"
    if _before(str(eg.get("early_until", "10:30") or "10:30")):
        return "early"
    close_min = int(get_recmtotal_settings().get("close_guard_min", 20))
    try:
        eh, em = _hm(end)
        end_m = eh * 60 + em
    except ValueError:
        end_m = 15 * 60 + 15
    now_m = now.hour * 60 + now.minute
    if close_min > 0 and now_m >= end_m - close_min:
        return "close_guard"
    return "active"


def apply_session_act_gate(result, *, now: datetime | None = None) -> None:
    """R11: entry_guard 시계와 buy_ok 정렬."""
    from utils.settings import get_auto_buy_settings

    cfg = get_recmtotal_settings()
    if not cfg.get("session_act_gate", True):
        return
    eg = get_entry_guard()
    phase = session_act_phase(now, eg)
    result.timing_phase = phase
    notes = dict(getattr(result, "rule_notes", None) or {})
    min_score = get_auto_buy_settings()["min_score"]
    min_pace = float(eg.get("min_value_pace", 0.5))
    n = 0
    for i in result.ranked:
        if i.total < min_score:
            continue
        if getattr(i, "log_action", "") == "buy_block":
            continue
        # buy_ok 이거나 점수만 충족한 후보
        if getattr(i, "log_action", "") not in ("buy_ok", "observe", ""):
            continue
        code = i.chart.code
        note = notes.get(code, "")
        tag = ""
        action = ""
        if phase == "closed":
            tag, action = "NO_ACT(장외)", "observe"
        elif phase == "gap_wait":
            if "CHASE" in note or "PREMIUM" in note:
                tag, action = "GAP_WAIT(추격)", "buy_block"
            else:
                tag, action = "GAP_WAIT", "observe"
        elif phase == "close_guard":
            liq = getattr(i.chart, "liquidity", None)
            pace = getattr(liq, "pace", None) if liq is not None else None
            if pace is None and liq is not None:
                pace = getattr(liq, "value_pace", None)
            if pace is not None and float(pace) < min_pace:
                tag, action = f"CLOSE_GUARD(pace={float(pace):.2f}<{min_pace:g})", "observe"
            else:
                tag, action = "CLOSE_GUARD", "observe"
        if not tag:
            continue
        _append_note(notes, code, tag)
        i.log_action = action
        i.log_note = tag[:80]
        n += 1
    result.rule_notes = notes
    prev = result.rule_summary or ""
    bit = f"세션:{phase}" + (f" {n}건" if n else "")
    result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit
    if n:
        result.ranked = _soft_demote(result.ranked, notes, result)


def apply_signal_freshness(result, *, now: datetime | None = None) -> None:
    """R10: 배치 연령 초과 시 STALE · buy_ok→observe."""
    cfg = get_recmtotal_settings()
    max_age = int(cfg.get("signal_max_age_sec", 900))
    if max_age <= 0:
        return
    now = now or datetime.now()
    run_at = getattr(result, "run_at", None) or now
    age = max(0.0, (now - run_at).total_seconds())
    result.signal_age_sec = int(age)
    if age <= max_age:
        return
    result.signal_stale = True
    if not cfg.get("stale_demote", True):
        prev = result.rule_summary or ""
        bit = f"STALE({int(age)}s>{max_age}s)"
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit
        return
    notes = dict(getattr(result, "rule_notes", None) or {})
    n = 0
    for i in result.ranked:
        if getattr(i, "log_action", "") != "buy_ok":
            continue
        code = i.chart.code
        tag = f"STALE(재채점권고·{int(age)}s)"
        _append_note(notes, code, tag)
        i.log_action = "observe"
        i.log_note = tag[:80]
        n += 1
    result.rule_notes = notes
    if n:
        result.ranked = _soft_demote(result.ranked, notes)
    prev = result.rule_summary or ""
    bit = f"STALE demote {n} ({int(age)}s>" + f"{max_age}s)"
    result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit


def apply_tape_confirm(result, *, market_open: bool | None = None, regime: str | None = None) -> None:
    """R13: buy_ok에 유동성 pace·체결강도·스프레드 게이트 (추가 TR 없음).

    장중(`market_open`)이고 `tape_fail_closed_intraday`이면 liquidity 미확인 시
    buy_ok를 observe로 강등한다. 장외는 기존 TAPE_SKIP(통과)을 유지한다.
    """
    from utils.settings import get_auto_buy_settings

    cfg = get_recmtotal_settings()
    if not cfg.get("tape_confirm", True):
        return
    if market_open is None:
        from utils.market_hours import is_market_open

        market_open = is_market_open()
    fail_closed = bool(cfg.get("tape_fail_closed_intraday", True))
    eg = get_entry_guard()
    min_pace = float(eg.get("min_value_pace", 0.5))
    min_str = float(cfg.get("tape_min_strength", 95))
    phase = session_act_phase()
    regime_label = _normalize_regime(regime) if regime is not None else _result_regime(result)
    base_min_str = min_str
    max_spread = int(eg.get("max_spread_ticks", 3))
    min_score = get_auto_buy_settings()["min_score"]
    notes = dict(getattr(result, "rule_notes", None) or {})
    n_wait = n_ok = n_skip = n_nodata = 0
    n_close_tight = 0

    def _nodata(code: str, item) -> None:
        nonlocal n_nodata
        tag = "TAPE_NO_DATA(장중유동성미확인)"
        _append_note(notes, code, tag)
        item.log_action = "observe"
        item.log_note = tag[:80]
        n_nodata += 1

    for i in result.ranked:
        if i.total < min_score or getattr(i, "log_action", "") != "buy_ok":
            continue
        code = i.chart.code
        liq = getattr(i.chart, "liquidity", None)
        if liq is None:
            if market_open and fail_closed:
                _nodata(code, i)
            else:
                _append_note(notes, code, "TAPE_SKIP")
                n_skip += 1
            continue
        tags: list[str] = []
        pace = getattr(liq, "pace", None)
        strength = getattr(liq, "strength", None)
        spread = getattr(liq, "spread_ticks", None)
        min_str = base_min_str
        if phase == "close_guard":
            close_str, _vwap = _close_guard_limits(cfg, regime=regime_label, score=float(i.total))
            min_str = max(base_min_str, close_str)
        if pace is not None and float(pace) < min_pace:
            tags.append(f"TAPE_WAIT(pace={float(pace):.2f}<{min_pace:g})")
        if strength is not None and float(strength) < min_str:
            tag_s = f"TAPE_WAIT(strength={float(strength):.0f}<{min_str:g})"
            if phase == "close_guard":
                tag_s += "·CLOSE"
                n_close_tight += 1
            tags.append(tag_s)
        if spread is not None and int(spread) > max_spread:
            tags.append(f"TAPE_WAIT(spread={int(spread)}틱>{max_spread})")
        if tags:
            tag = " · ".join(tags)
            _append_note(notes, code, tag)
            i.log_action = "observe"
            i.log_note = tag[:80]
            n_wait += 1
        elif pace is None and strength is None and spread is None:
            if market_open and fail_closed:
                _nodata(code, i)
            else:
                _append_note(notes, code, "TAPE_SKIP")
                n_skip += 1
        else:
            _append_note(notes, code, "TAPE_OK")
            n_ok += 1
    result.rule_notes = notes
    result.close_tightened_demotes = int(getattr(result, "close_tightened_demotes", 0) or 0) + n_close_tight
    if n_wait or n_nodata:
        result.ranked = _soft_demote(result.ranked, notes, result)
    bits = []
    if n_wait:
        bits.append(f"TAPE대기 {n_wait}")
    if n_ok:
        bits.append(f"TAPE통과 {n_ok}")
    if n_nodata:
        bits.append(f"TAPE미확인 {n_nodata}")
    if n_skip:
        bits.append(f"TAPE스킵 {n_skip}")
    if phase == "close_guard":
        close_floor, _vwap = _close_guard_limits(cfg, regime="", score=0.0)
        bits.append(f"마감체결≥{close_floor:g}")
    if bits:
        prev = result.rule_summary or ""
        bit = " · ".join(bits)
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit


def _ref_price_with_source(result, item) -> tuple[float, bool]:
    """R14용 기준가: (가격, 실시간시세여부). live_quotes 양수 → live, 아니면 close 폴백."""
    code = item.chart.code
    quotes = getattr(result, "live_quotes", None) or {}
    live = quotes.get(code)
    if live and live > 0:
        return float(live), True
    metrics = getattr(item.chart, "metrics", None) or {}
    close = float(metrics.get("close") or 0)
    return (close if close > 0 else 0.0), False


def _ref_price(result, item) -> float:
    """R14용 기준가: live_quotes → metrics.close (하위 호환)."""
    return _ref_price_with_source(result, item)[0]


def _vwap_of(item) -> float:
    """장중 VWAP — metrics.vwap 또는 liquidity.vwap. 없으면 0 (계산 스킵)."""
    metrics = getattr(item.chart, "metrics", None) or {}
    try:
        v = float(metrics.get("vwap") or 0)
        if v > 0:
            return v
    except (TypeError, ValueError):
        pass
    liq = getattr(item.chart, "liquidity", None)
    if liq is not None:
        try:
            v = float(getattr(liq, "vwap", 0) or 0)
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
    return 0.0


def apply_entry_zone_gate(result, *, market_open: bool | None = None, regime: str | None = None) -> None:
    """R14: live/close ↔ plan.entry 근접만 buy_ok 유지.

    장중이고 `entry_zone_require_live_intraday`이면 live_quotes 없이
    전일 종가로 ENTRY_ZONE을 부여하지 않고 observe로 강등한다.
    마감 가드 구간에서는 VWAP 괴리 상한(`close_max_vwap_premium_pct`)을 적용한다.
    """
    from utils.settings import get_auto_buy_settings

    cfg = get_recmtotal_settings()
    if not cfg.get("entry_zone_gate", True):
        return
    if market_open is None:
        from utils.market_hours import is_market_open

        market_open = is_market_open()
    require_live = bool(cfg.get("entry_zone_require_live_intraday", True))
    eg = get_entry_guard()
    below = float(cfg.get("entry_zone_below_pct", 3.0))
    above = float(eg.get("plan_max_premium_pct", 2.0))
    phase = session_act_phase()
    regime_label = _normalize_regime(regime) if regime is not None else _result_regime(result)
    try:
        close_vwap_cap = max(0.0, float(cfg.get("close_max_vwap_premium_pct", 1.5)))
    except (TypeError, ValueError):
        close_vwap_cap = 1.5
    min_score = get_auto_buy_settings()["min_score"]
    notes = dict(getattr(result, "rule_notes", None) or {})
    n_zone = n_dip = n_high = n_stop = n_nolive = n_vwap = 0
    for i in list(result.ranked):
        if i.total < min_score:
            continue
        if getattr(i, "log_action", "") != "buy_ok":
            continue
        code = i.chart.code
        plan = getattr(i.chart, "plan", None) or {}
        entry = float(plan.get("entry") or 0)
        stop = float(plan.get("stop") or 0)
        if entry <= 0:
            continue
        px, is_live = _ref_price_with_source(result, i)
        if market_open and require_live and not is_live:
            tag = "ZONE_NO_LIVE(실시간시세미확인)"
            _append_note(notes, code, tag)
            i.log_action = "observe"
            i.log_note = tag[:80]
            n_nolive += 1
            continue
        if px <= 0:
            continue
        if stop > 0 and px <= stop:
            tag = f"BELOW_STOP(px={px:,.0f}≤stop={stop:,.0f})"
            _append_note(notes, code, tag)
            i.log_action = "buy_block"
            i.log_note = tag[:80]
            n_stop += 1
            continue
        # 마감 가드: VWAP 대비 추격 제한 (vwap/price≤0 이면 스킵 — ZeroDivision 방지)
        if phase == "close_guard":
            vwap = _vwap_of(i)
            _eff_str, eff_vwap = _close_guard_limits(cfg, regime=regime_label, score=float(i.total))
            close_vwap_cap = max(0.0, eff_vwap)
            if vwap > 0 and px > 0:
                vwap_prem = (px / vwap - 1.0) * 100.0
                if vwap_prem > close_vwap_cap + 1e-9:
                    tag = f"CLOSE_VWAP_CHASE(+{vwap_prem:.1f}%>+{close_vwap_cap:g}%)"
                    _append_note(notes, code, tag)
                    i.log_action = "observe"
                    i.log_note = tag[:80]
                    n_vwap += 1
                    continue
        dist = (px / entry - 1.0) * 100.0
        if -below <= dist <= above:
            _append_note(notes, code, f"ENTRY_ZONE(dist={dist:+.1f}%)")
            n_zone += 1
            continue
        if dist < -below:
            tag = f"DIP_WAIT(dist={dist:+.1f}%<-{below:g}%)"
            _append_note(notes, code, tag)
            i.log_action = "observe"
            i.log_note = tag[:80]
            n_dip += 1
        else:
            tag = f"ZONE_HIGH(dist={dist:+.1f}%>+{above:g}%)"
            _append_note(notes, code, tag)
            i.log_action = "observe"
            i.log_note = tag[:80]
            n_high += 1
    result.rule_notes = notes
    if n_vwap:
        result.close_tightened_demotes = int(getattr(result, "close_tightened_demotes", 0) or 0) + n_vwap
    if n_dip or n_high or n_stop or n_nolive or n_vwap:
        result.ranked = _soft_demote(result.ranked, notes, result)
    bits = []
    if n_zone:
        bits.append(f"진입밴드 {n_zone}")
    if n_dip:
        bits.append(f"DIP대기 {n_dip}")
    if n_high:
        bits.append(f"ZONE높음 {n_high}")
    if n_stop:
        bits.append(f"손절이하 {n_stop}")
    if n_nolive:
        bits.append(f"시세미확인 {n_nolive}")
    if n_vwap:
        bits.append(f"마감VWAP {n_vwap}")
    if bits:
        prev = result.rule_summary or ""
        bit = " · ".join(bits)
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit


def format_backfill_close_guard_summary(result) -> str:
    """백필·마감가드 텔레그램 요약 (이모지 없음)."""
    from trading.report_format import SEP

    scanned = int(getattr(result, "live_scanned", 0) or 0)
    passed = int(getattr(result, "live_passed", 0) or 0)
    cfg = get_recmtotal_settings()
    target = int(cfg.get("live_check_top_n", 5))
    max_scan = int(cfg.get("live_check_max_scan", 16))
    close_demotes = int(getattr(result, "close_tightened_demotes", 0) or 0)
    notes = getattr(result, "rule_notes", None) or {}
    reason_counts: dict[str, int] = {}
    for note in notes.values():
        for token in (
            "PREMIUM",
            "CHASE_LIVE",
            "TAPE_WAIT",
            "CLOSE_VWAP_CHASE",
            "LIVE_SCAN_CAP",
            "LIVE_SKIP",
        ):
            if token in (note or ""):
                reason_counts[token] = reason_counts.get(token, 0) + 1
    reason_bits = ", ".join(f"{k} {v}" for k, v in list(reason_counts.items())[:6]) or "없음"
    phase = getattr(result, "timing_phase", "") or session_act_phase()
    close_str = float(cfg.get("tape_close_min_strength", 105.0))
    vwap_cap = float(cfg.get("close_max_vwap_premium_pct", 1.5))
    lines = [
        SEP,
        "[1] 통합추천 실전룰 백필 및 마감가드 점검",
        f"* 실시간 스캔: 총 {scanned}종목 스캔 (목표 통과 {passed}/{target}종목 확보, 스캔상한 {max_scan})",
        f"- 강등 사유: {reason_bits}",
    ]
    if phase == "close_guard" or close_demotes:
        lines.append(
            f"- 마감 구간: 체결강도 하한 {close_str:g} / VWAP 괴리 상한 +{vwap_cap:g}% "
            f"(마감강등 {close_demotes})"
        )
    lines.append(
        f"> 요약: LIVE 백필 검증·마감가드 (스캔 {scanned} · 통과 {passed} · 마감강등 {close_demotes})"
    )
    lines.append(SEP)
    return "\n".join(lines)


def _sector_name(item) -> str:
    fit = getattr(item.chart, "sector_fit", None)
    if fit is None:
        return "미분류"
    sector = getattr(fit, "sector", None)
    name = getattr(sector, "name", None) if sector is not None else None
    return str(name).strip() if name else "미분류"


def apply_sector_crowd(result, *, regime: str | None = None) -> None:
    """R15: 섹터당 buy_ok 상한 · 초과분 observe."""
    from utils.settings import get_auto_buy_settings

    cfg = get_recmtotal_settings()
    if not cfg.get("sector_crowd_gate", True):
        return
    keep_n = max(1, int(cfg.get("crowd_keep_n", 2)))
    regime_label = _normalize_regime(regime) if regime is not None else _result_regime(result)
    if regime_label == "BULL":
        try:
            keep_bull = int(cfg.get("crowd_keep_n_bull", 3))
        except (TypeError, ValueError):
            keep_bull = 3
        keep_n = max(keep_n, keep_bull)
    min_score = get_auto_buy_settings()["min_score"]
    groups: dict[str, list] = {}
    for i in result.ranked:
        if getattr(i, "log_action", "") != "buy_ok":
            continue
        if i.total < min_score:
            continue
        groups.setdefault(_sector_name(i), []).append(i)
    notes = dict(getattr(result, "rule_notes", None) or {})
    n = 0
    for sector, items in groups.items():
        if len(items) <= keep_n:
            continue
        ordered = sorted(
            items,
            key=lambda x: (x.total, getattr(x.sd, "total", 0), avg_value20(x)),
            reverse=True,
        )
        for rank, i in enumerate(ordered, 1):
            if rank <= keep_n:
                continue
            code = i.chart.code
            tag = f"CROWD({sector}·{rank}/{len(ordered)}·keep{keep_n})"
            _append_note(notes, code, tag)
            i.log_action = "observe"
            i.log_note = tag[:80]
            n += 1
    result.rule_notes = notes
    if n:
        result.ranked = _soft_demote(result.ranked, notes, result)
        prev = result.rule_summary or ""
        bit = f"섹터과밀 demote {n}"
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit


def apply_recmtotal_rules(result) -> None:
    """Gemini enrich 직전 규칙 패스 (R7–R9)."""
    try:
        apply_scale_operability(result)
    except Exception as exc:
        print(f"{LOG} scale: {exc}", flush=True)
    try:
        apply_rule_entry_filters(result)
    except Exception as exc:
        print(f"{LOG} entry: {exc}", flush=True)


def apply_recmtotal_timing_rules(result, host: str | None = None, *, now: datetime | None = None) -> None:
    """Gemini enrich 이후 타이밍 패스 (R12→R13→R14→R11→R15→R10)."""
    cfg = get_recmtotal_settings()
    result._timing_demote_cap = _timing_demote_cap(cfg)
    result._timing_demote_count = {}
    result._timing_frozen_notes = {}
    result._timing_last_notes = dict(getattr(result, "rule_notes", None) or {})
    try:
        apply_live_entry_check(result, host=host)
    except Exception as exc:
        print(f"{LOG} live: {exc}", flush=True)
    result._timing_last_notes = dict(getattr(result, "rule_notes", None) or {})
    try:
        apply_tape_confirm(result)
    except Exception as exc:
        print(f"{LOG} tape: {exc}", flush=True)
    try:
        apply_entry_zone_gate(result)
    except Exception as exc:
        print(f"{LOG} zone: {exc}", flush=True)
    try:
        apply_session_act_gate(result, now=now)
    except Exception as exc:
        print(f"{LOG} session: {exc}", flush=True)
    try:
        apply_sector_crowd(result)
    except Exception as exc:
        print(f"{LOG} crowd: {exc}", flush=True)
    try:
        apply_signal_freshness(result, now=now)
    except Exception as exc:
        print(f"{LOG} freshness: {exc}", flush=True)
