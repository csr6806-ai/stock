"""조건검색식 이름 → 전략 키 해석 및 종목·전략군 금액 상한 계산.

API 호출·텔레그램 전송 없이 설정과 조건식 이름만으로 동작한다.
조건식 번호 목록이 비었거나 이름을 모르면 default(상한 없음)로 폴백한다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

# 긴 키를 먼저 매칭해 '역매공파'가 부분 문자열에 가려지지 않게 한다.
STRATEGY_KEYWORDS = ("역매공파", "스윙", "단타")
DEFAULT_STRATEGY_KEY = "default"
_NAMES_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "condition_names.json"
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
