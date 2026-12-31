"""조건검색식 이름 → 전략 키 해석 및 종목·전략군 금액 상한 계산.

API 호출·텔레그램 전송 없이 설정과 조건식 이름만으로 동작한다.
조건식 번호 목록이 비었거나 이름을 모르면 default(상한 없음)로 폴백한다.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

# 긴 키를 먼저 매칭해 '역매공파'가 부분 문자열에 가려지지 않게 한다.
STRATEGY_KEYWORDS = ("역매공파", "스윙", "단타")
DEFAULT_STRATEGY_KEY = "default"
_NAMES_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "condition_names.json"
_META_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "position_strategy_meta.json"
_META_LOCK = threading.Lock()
_SEQ_PREFIX = re.compile(r"^(\d+)")

_FALLBACK_CFG: dict = {
    "amount_caps_enabled": True,
    "amount_cap_mode": "strict_min",
    "keep_stricter_amount_on_overlap": True,
    "reallocate_capped_remainder": True,
    "amount_caps_krw": {"단타": 30_000_000, "스윙": 50_000_000, "역매공파": 70_000_000},
    "max_adv_pct": {"단타": 1.0, "스윙": 1.5, "역매공파": 2.0},
    "group_max_amount_krw": {"단타": 0, "스윙": 0, "역매공파": 0},
    "first_tranche_ratio": {"단타": 1.0, "스윙": 0.6, "역매공파": 0.5},
    "min_order_amount_override_krw": {"단타": 100_000, "스윙": 100_000, "역매공파": 100_000},
}


def load_condition_names_file(path: Path | None = None) -> dict[str, str]:
    """condition_names.json 만 읽는다. 없거나 깨지면 빈 dict (API 조회 없음)."""
    target = path or _NAMES_FILE
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        try:
            seq = str(key).strip()
            name = str(value).strip()
        except Exception:
            continue
        if seq and name:
            out[seq] = name
    return out


def load_condition_strategy_cfg(cfg: dict | None = None) -> dict:
    """호출자가 준 cfg, 없으면 settings-default 와 settings.json 병합본."""
    if isinstance(cfg, dict) and cfg:
        merged = dict(_FALLBACK_CFG)
        for key, value in cfg.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                nested = dict(merged[key])
                nested.update(value)
                merged[key] = nested
            else:
                merged[key] = value
        return merged
    try:
        from utils.settings import get_condition_strategy_settings

        loaded = get_condition_strategy_settings()
        if isinstance(loaded, dict) and loaded:
            return load_condition_strategy_cfg(loaded)
    except Exception:
        pass
    return dict(_FALLBACK_CFG)


def _as_positive_int(raw) -> int | None:
    """양수 금액만 반환. 0·음수·타입 오류는 None (상한 없음)."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        try:
            value = int(float(str(raw).replace(",", "").strip()))
        except (TypeError, ValueError):
            return None
    if value <= 0:
        return None
    return value


def _as_nonneg_float(raw) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value != value:  # NaN
        return None
    return value


def _strategy_from_text(text: str) -> str | None:
    blob = str(text or "")
    if not blob:
        return None
    for key in STRATEGY_KEYWORDS:
        if key in blob:
            return key
    return None


def _seq_id(raw: str) -> str:
    text = str(raw or "").strip()
    match = _SEQ_PREFIX.match(text)
    return match.group(1) if match else text


def _cap_for_strategy(strategy_key: str, cfg: dict) -> int | None:
    caps = cfg.get("amount_caps_krw")
    if not isinstance(caps, dict):
        return None
    return _as_positive_int(caps.get(strategy_key))


def _matched_strategies(
    cond_seqs: list[str] | None,
    names_map: dict[str, str] | None,
) -> list[tuple[str, str]]:
    """[(seq, strategy_key), ...] — 매칭된 항목만, 입력 순서 유지."""
    names = names_map if isinstance(names_map, dict) else {}
    matched: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in cond_seqs or []:
        seq = str(raw or "").strip()
        if not seq:
            continue
        key = _strategy_from_text(seq)
        if key is None:
            mapped = names.get(seq) or names.get(_seq_id(seq)) or ""
            key = _strategy_from_text(mapped)
        if key is None or seq in seen:
            continue
        seen.add(seq)
        matched.append((seq, key))
    return matched


def resolve_amount_cap_krw(
    cond_seqs: list[str],
    *,
    names_map: dict[str, str] | None = None,
    cfg: dict | None = None,
) -> tuple[int | None, str, str]:
    """조건식 목록 → (최대금액|None, 전략키, 사유태그).

    keep_stricter_amount_on_overlap=true 이면 매칭된 상한 중 최솟값.
    false 이면 첫 조건식(대표)의 상한.
    """
    try:
        block = load_condition_strategy_cfg(cfg)
        if not bool(block.get("amount_caps_enabled", True)):
            matched = _matched_strategies(cond_seqs, names_map)
            key = matched[0][1] if matched else DEFAULT_STRATEGY_KEY
            return None, key, ""
        names = names_map if names_map is not None else load_condition_names_file()
        matched = _matched_strategies(cond_seqs, names)
        if not matched:
            return None, DEFAULT_STRATEGY_KEY, ""
        keep_strict = bool(block.get("keep_stricter_amount_on_overlap", True))
        chosen_key = matched[0][1]
        chosen_cap = _cap_for_strategy(chosen_key, block)
        if keep_strict and len(matched) > 1:
            best_cap: int | None = None
            best_key = chosen_key
            for _seq, key in matched:
                cap = _cap_for_strategy(key, block)
                if cap is None:
                    continue
                if best_cap is None or cap < best_cap:
                    best_cap = cap
                    best_key = key
            if best_cap is not None:
                chosen_key, chosen_cap = best_key, best_cap
        if chosen_cap is None:
            return None, DEFAULT_STRATEGY_KEY if chosen_key not in STRATEGY_KEYWORDS else chosen_key, ""
        return chosen_cap, chosen_key, f"COND_CAP_{chosen_key}"
    except Exception:
        return None, DEFAULT_STRATEGY_KEY, ""


def resolve_liquidity_cap_krw(
    avg_value_krw: float | int | None,
    strategy_key: str,
    cfg: dict | None = None,
) -> int | None:
    """일평균 거래대금(원) × max_adv_pct%. 미조회·0 이하·비율 없음이면 None."""
    try:
        if avg_value_krw is None:
            return None
        adv = float(avg_value_krw)
        if adv <= 0:
            return None
        block = load_condition_strategy_cfg(cfg)
        if not bool(block.get("amount_caps_enabled", True)):
            return None
        pcts = block.get("max_adv_pct")
        if not isinstance(pcts, dict):
            return None
        pct = _as_nonneg_float(pcts.get(strategy_key))
        if pct is None or pct <= 0:
            return None
        cap = int(adv * (pct / 100.0))
        return cap if cap > 0 else None
    except Exception:
        return None


def resolve_first_tranche_ratio(strategy_key: str, cfg: dict | None = None) -> float | None:
    """전략별 1차 진입 비율. 미지정·default 는 None (기존 1/MAX_STEP 유지)."""
    try:
        key = str(strategy_key or DEFAULT_STRATEGY_KEY)
        if key == DEFAULT_STRATEGY_KEY:
            return None
        block = load_condition_strategy_cfg(cfg)
        ratios = block.get("first_tranche_ratio")
        if not isinstance(ratios, dict) or key not in ratios:
            return None
        ratio = _as_nonneg_float(ratios.get(key))
        if ratio is None or ratio <= 0:
            return None
        return max(0.0, min(1.0, ratio))
    except Exception:
        return None


def resolve_min_order_override_krw(strategy_key: str, cfg: dict | None = None) -> int | None:
    """전략별 최소 주문 하한. 없거나 오류면 None (auto_buy.min_order_amount_krw 사용)."""
    try:
        key = str(strategy_key or DEFAULT_STRATEGY_KEY)
        if key == DEFAULT_STRATEGY_KEY:
            return None
        block = load_condition_strategy_cfg(cfg)
        overrides = block.get("min_order_amount_override_krw")
        if not isinstance(overrides, dict) or key not in overrides:
            return None
        return _as_positive_int(overrides.get(key))
    except Exception:
        return None


def calc_remaining_cond_cap(
    max_amount_krw: int | None,
    held_value_krw: int,
    pending_value_krw: int = 0,
) -> int | None:
    """누적 잔여 한도 = max(0, 상한 − 보유평가 − 미체결예정). 상한 없으면 None."""
    cap = _as_positive_int(max_amount_krw)
    if cap is None:
        return None
    try:
        held = max(0, int(held_value_krw or 0))
    except (TypeError, ValueError):
        held = 0
    try:
        pending = max(0, int(pending_value_krw or 0))
    except (TypeError, ValueError):
        pending = 0
    return max(0, cap - held - pending)


def check_group_exposure_cap(
    strategy_key: str,
    alloc_krw: int,
    group_held_krw: int,
    group_pending_krw: int,
    cfg: dict | None = None,
) -> tuple[int, bool]:
    """전략군 총노출 상한. 설정 0 이하면 비활성 → (alloc, False)."""
    try:
        alloc = max(0, int(alloc_krw or 0))
    except (TypeError, ValueError):
        alloc = 0
    try:
        block = load_condition_strategy_cfg(cfg)
        groups = block.get("group_max_amount_krw")
        if not isinstance(groups, dict):
            return alloc, False
        cap = _as_positive_int(groups.get(strategy_key))
        if cap is None:
            return alloc, False
        try:
            held = max(0, int(group_held_krw or 0))
        except (TypeError, ValueError):
            held = 0
        try:
            pending = max(0, int(group_pending_krw or 0))
        except (TypeError, ValueError):
            pending = 0
        room = max(0, cap - held - pending)
        if alloc > room:
            return room, True
        return alloc, False
    except Exception:
        return max(0, int(alloc_krw or 0) if str(alloc_krw).lstrip("-").isdigit() else 0), False


def format_manwon(amount_krw: int | None) -> str:
    """원 → '3,000만원' 표시. None 이면 '없음'."""
    if amount_krw is None:
        return "없음"
    try:
        value = int(amount_krw)
    except (TypeError, ValueError):
        return "없음"
    if value % 10_000 == 0:
        return f"{value // 10_000:,}만원"
    return f"{value:,}원"


@dataclass
class ConditionStrategyProfile:
    strategy_key: str = DEFAULT_STRATEGY_KEY
    primary_cond_seq: str = ""
    primary_cond_name: str = ""
    priority_rank: int = 999
    matched_cond_seqs: list[str] = field(default_factory=list)
    max_hold_bdays: int | None = None
    max_hold_cdays: int | None = None
    same_day_exit: bool = False
    force_exit_next_day: bool = False
    entry_cutoff_hhmm: str = ""
    stop_min_pct: float | None = None
    stop_max_pct: float | None = None
    tp1_min_pct: float | None = None
    tp2_atr_mult: float | None = None
    stagnant_days: int | None = None


def _hhmm(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) == 4 and text.isdigit():
        return f"{text[:2]}:{text[2:]}"
    return text


def _parse_date(raw) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text[:10] if fmt == "%Y-%m-%d" else text[:8], fmt).date()
        except ValueError:
            continue
    return None


def _is_business_day(day: date) -> bool:
    from utils.krx_calendar import is_krx_trading_day

    return is_krx_trading_day(day)


def count_business_days(start_date, end_date) -> int:
    """매수일 다음 거래일부터 기준일까지 영업일 수. 당일이면 0."""
    start = _parse_date(start_date)
    end = _parse_date(end_date)
    if start is None or end is None or end <= start:
        return 0
    count = 0
    cur = start + timedelta(days=1)
    while cur <= end:
        if _is_business_day(cur):
            count += 1
        cur += timedelta(days=1)
    return count


def _cond_name(seq: str, names_map: dict[str, str] | None) -> str:
    seq = str(seq or "").strip()
    if isinstance(names_map, dict):
        return str(names_map.get(seq) or names_map.get(_seq_id(seq)) or "")
    try:
        return str(load_condition_names_file().get(seq) or "")
    except Exception:
        return ""


def match_strategy_key(cond_name: str, cfg: dict | None = None) -> str:
    try:
        block = load_condition_strategy_cfg(cfg)
        text = str(cond_name or "").replace(" ", "")
        if not text:
            return DEFAULT_STRATEGY_KEY
        profiles = block.get("profiles") if isinstance(block.get("profiles"), dict) else {}
        keywords = block.get("priority_keywords")
        order = [str(k) for k in keywords] if isinstance(keywords, list) and keywords else list(STRATEGY_KEYWORDS)
        for key in order:
            profile = profiles.get(key) if isinstance(profiles.get(key), dict) else {}
            keys = profile.get("keywords") if isinstance(profile.get("keywords"), list) else [key]
            if any(str(token).replace(" ", "") in text for token in keys if str(token).strip()):
                return str(key)
        return _strategy_from_text(text) or DEFAULT_STRATEGY_KEY
    except Exception:
        return DEFAULT_STRATEGY_KEY


def _priority_rank(seq: str, name: str, cfg: dict, input_order: list[str]) -> tuple[int, int, int]:
    override = cfg.get("seq_priority_override") if isinstance(cfg.get("seq_priority_override"), dict) else {}
    if str(seq) in override:
        try:
            return (0, int(override[str(seq)]), 0)
        except (TypeError, ValueError):
            pass
    key = match_strategy_key(name or seq, cfg)
    keywords = cfg.get("priority_keywords")
    order = [str(k) for k in keywords] if isinstance(keywords, list) and keywords else ["단타", "역매공파", "스윙"]
    key_rank = order.index(key) if key in order else len(order)
    try:
        input_rank = input_order.index(str(seq))
    except ValueError:
        try:
            input_rank = int(seq)
        except (TypeError, ValueError):
            input_rank = 999
    return (1, key_rank, input_rank)


def pick_primary_cond_seq(
    cond_seqs: list[str],
    *,
    names_map: dict[str, str] | None = None,
    cfg: dict | None = None,
) -> tuple[str, str, int]:
    """대표 조건식 번호, 전략키, 우선순위(작을수록 우선)."""
    try:
        block = load_condition_strategy_cfg(cfg)
        seqs = []
        seen: set[str] = set()
        for raw in cond_seqs or []:
            seq = str(raw or "").strip()
            if seq and seq not in seen:
                seen.add(seq)
                seqs.append(seq)
        if not seqs:
            return "", DEFAULT_STRATEGY_KEY, 999
        try:
            from utils.settings import get_auto_buy_settings

            input_order = [
                part.strip()
                for part in str(get_auto_buy_settings().get("cond_seq") or "").split(",")
                if part.strip()
            ]
        except Exception:
            input_order = list(seqs)
        ranked = sorted(
            seqs,
            key=lambda seq: _priority_rank(seq, _cond_name(seq, names_map), block, input_order),
        )
        primary = ranked[0]
        name = _cond_name(primary, names_map)
        key = match_strategy_key(name or primary, block)
        _group, key_rank, _tie = _priority_rank(primary, name, block, input_order)
        return primary, key, int(key_rank)
    except Exception:
        first = str((cond_seqs or [""])[0] or "")
        return first, DEFAULT_STRATEGY_KEY, 999


def reorder_cond_seqs(
    cond_seqs: list[str],
    *,
    names_map: dict[str, str] | None = None,
    cfg: dict | None = None,
) -> list[str]:
    block = load_condition_strategy_cfg(cfg)
    seqs = []
    seen: set[str] = set()
    for raw in cond_seqs or []:
        seq = str(raw or "").strip()
        if seq and seq not in seen:
            seen.add(seq)
            seqs.append(seq)
    try:
        from utils.settings import get_auto_buy_settings

        input_order = [
            part.strip()
            for part in str(get_auto_buy_settings().get("cond_seq") or "").split(",")
            if part.strip()
        ]
    except Exception:
        input_order = list(seqs)
    return sorted(
        seqs,
        key=lambda seq: _priority_rank(seq, _cond_name(seq, names_map), block, input_order),
    )


def resolve_strategy_profile(
    cond_seqs: list[str],
    *,
    names_map: dict[str, str] | None = None,
    cfg: dict | None = None,
) -> ConditionStrategyProfile:
    block = load_condition_strategy_cfg(cfg)
    primary, key, rank = pick_primary_cond_seq(cond_seqs, names_map=names_map, cfg=block)
    ordered = reorder_cond_seqs(cond_seqs, names_map=names_map, cfg=block)
    profile = ConditionStrategyProfile(
        strategy_key=key or DEFAULT_STRATEGY_KEY,
        primary_cond_seq=primary,
        primary_cond_name=_cond_name(primary, names_map),
        priority_rank=rank,
        matched_cond_seqs=ordered,
    )
    raw = (block.get("profiles") or {}).get(key) if isinstance(block.get("profiles"), dict) else None
    if not isinstance(raw, dict) or key == DEFAULT_STRATEGY_KEY:
        return profile
    profile.max_hold_bdays = int(raw["max_hold_bdays"]) if raw.get("max_hold_bdays") is not None else None
    profile.max_hold_cdays = int(raw["max_hold_cdays"]) if raw.get("max_hold_cdays") is not None else None
    profile.same_day_exit = bool(raw.get("same_day_exit", False))
    profile.force_exit_next_day = bool(raw.get("force_exit_next_day", False))
    profile.entry_cutoff_hhmm = str(raw.get("entry_cutoff_hhmm") or "")
    for attr in ("stop_min_pct", "stop_max_pct", "tp1_min_pct", "tp2_atr_mult"):
        if raw.get(attr) is not None:
            setattr(profile, attr, float(raw.get(attr)))
    if raw.get("stagnant_days") is not None:
        profile.stagnant_days = int(raw.get("stagnant_days"))
    return profile


def is_entry_allowed_now(profile: ConditionStrategyProfile, now_hhmm: str) -> tuple[bool, str]:
    cutoff = _hhmm(getattr(profile, "entry_cutoff_hhmm", "") or "")
    now = _hhmm(now_hhmm)
    if not cutoff or not now:
        return True, ""
    if now >= cutoff and profile.strategy_key not in ("", DEFAULT_STRATEGY_KEY):
        return False, f"{profile.strategy_key} 진입 마감({cutoff})"
    return True, ""


def evaluate_hold_expiry(
    meta: dict,
    today: date,
    now_hhmm: str,
    cfg: dict | None = None,
) -> tuple[bool, str, bool]:
    try:
        block = load_condition_strategy_cfg(cfg)
        if not isinstance(meta, dict):
            return False, "", False
        key = str(meta.get("strategy_key") or DEFAULT_STRATEGY_KEY)
        if key in ("", DEFAULT_STRATEGY_KEY) or not bool(block.get("enabled", True)):
            return False, "", False
        bought = _parse_date(meta.get("bought_date"))
        day = _parse_date(today) or date.today()
        if bought is None:
            return False, "", False
        bdays = count_business_days(bought, day)
        cdays = max(0, (day - bought).days)
        now = _hhmm(now_hhmm)
        force_at = _hhmm(str(block.get("force_exit_hhmm") or "15:15"))
        catchup_at = _hhmm(str(block.get("next_day_force_exit_from") or "10:00"))
        if key == "단타":
            if bdays >= 1 or bool(meta.get("overnight_force_exit")):
                if now >= catchup_at:
                    return True, "단타 당일 미매도 · 다음 거래일 10:00 강제 청산", True
                return False, "", False
            if bdays == 0 and now >= force_at:
                return True, "단타 당일 청산(15:15 도달)", False
            return False, "", False
        if key == "역매공파":
            if bdays >= 5 and now >= force_at:
                return True, "역매공파 최대 1주(5영업일) 만기 청산", False
            if (cdays >= 7 or bdays >= 6) and now >= catchup_at:
                return True, "역매공파 만기 미매도 · 다음 거래일 10:00 강제 청산", False
            return False, "", False
        if key == "스윙":
            if bdays >= 10 and now >= force_at:
                return True, "스윙 최대 2주(10영업일) 만기 청산", False
            if (cdays >= 14 or bdays >= 11) and now >= catchup_at:
                return True, "스윙 만기 미매도 · 다음 거래일 10:00 강제 청산", False
            return False, "", False
        return False, "", False
    except Exception:
        return False, "", False


def load_position_strategy_meta(path: Path | None = None) -> dict:
    target = path or _META_FILE
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def save_position_strategy_meta(
    code: str,
    meta: dict,
    *,
    cfg: dict | None = None,
    path: Path | None = None,
    new_entry: bool = False,
) -> dict:
    """보유 전략 메타를 원자적으로 저장. 추가 매수 시 더 짧은 보유 기한을 유지.

    new_entry 이면 이전 보유의 매수일을 이어받지 않는다.
    """
    target = path or _META_FILE
    block = load_condition_strategy_cfg(cfg)
    code = str(code or "").strip()
    with _META_LOCK:
        data = load_position_strategy_meta(target)
        prev = data.get(code) if isinstance(data.get(code), dict) else None
        merged = dict(meta or {})
        if prev and not new_entry and bool(block.get("keep_stricter_hold_on_add", True)):
            prev_days = prev.get("max_hold_bdays")
            new_days = merged.get("max_hold_bdays")
            try:
                if prev_days is not None and (new_days is None or int(prev_days) <= int(new_days)):
                    keep = dict(prev)
                    keep["matched_cond_seqs"] = list(
                        dict.fromkeys(
                            list(prev.get("matched_cond_seqs") or [])
                            + list(merged.get("matched_cond_seqs") or [])
                        )
                    )
                    merged = keep
            except (TypeError, ValueError):
                merged = dict(prev)
        data[code] = merged
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)
        return merged


def overlay_exit_cfg(cfg: dict | None, code: str, *, path: Path | None = None) -> dict | None:
    """전략 메타가 있으면 손절·익절 설정을 덮어쓴 사본을 반환. 없으면 원본."""
    meta = load_position_strategy_meta(path).get(str(code or ""))
    if not isinstance(meta, dict):
        return cfg
    key = str(meta.get("strategy_key") or "")
    if key in ("", DEFAULT_STRATEGY_KEY):
        return cfg
    profile = resolve_strategy_profile(
        list(meta.get("matched_cond_seqs") or [meta.get("primary_cond_seq") or ""]),
        names_map={str(meta.get("primary_cond_seq") or ""): str(meta.get("primary_cond_name") or key)},
    )
    base = dict(cfg or {})
    if profile.stop_min_pct is not None:
        base["stop_min_pct"] = profile.stop_min_pct
    if profile.stop_max_pct is not None:
        base["stop_max_pct"] = profile.stop_max_pct
    if profile.tp1_min_pct is not None:
        base["tp1_min_pct"] = profile.tp1_min_pct
    if profile.tp2_atr_mult is not None:
        base["tp2_atr_mult"] = profile.tp2_atr_mult
    if profile.stagnant_days is not None:
        base["stagnant_days"] = profile.stagnant_days
    return base


def avg_value_to_krw(avg_value_mil: float | int | None) -> float | None:
    """BuyCandidate.avg_value(백만원) → 원. 0 이하는 None."""
    try:
        if avg_value_mil is None:
            return None
        mil = float(avg_value_mil)
    except (TypeError, ValueError):
        return None
    if mil <= 0:
        return None
    return mil * 1_000_000.0
