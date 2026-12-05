"""전략 임계값 외부화 (Hot-Reload) — config/data/scoring_params.json.

  섹션 = 모듈 이름 (recm_scoring · market_analyzer), 키 = 모듈 상수 이름 (LOOKBACK_DAYS · TREND_UP_PTS …).
  모듈은 맨 끝에서 bind() 로 등록한다 → ScoringParams(생성 시 JSON 섹션을 읽어 속성으로 할당) 값을 모듈 상수에 반영.
  코드에 적힌 상수 값이 기본값이다. 파일이 없으면 기본값으로 만들고, 키가 빠졌거나 형식이 틀리면 그 키만 기본값 (오류는 로그).
  파일 전체가 깨졌거나 드라이브가 끊겨 못 읽으면 마지막으로 정상 읽은 값을 유지한다 (utils.file_io).
  모듈 함수는 상수를 호출 시점에 읽으므로 값을 바꾸면 다음 계산부터 반영된다.
  다른 모듈은 `from 모듈 import 상수` 로 사본을 만들지 말고 `모듈.상수` 로 읽어야 반영된다.

  reload_params()   파일을 다시 읽어 등록된 모든 모듈 상수를 교체 → {섹션: {키: (이전, 이후)}}
  maybe_reload()    파일 수정 시각이 바뀌었을 때만 reload (확인은 최대 _RECHECK_SEC 에 한 번) — 채점 진입점에서 호출
  set_param()       값 검증 → JSON 원자적 저장 → reload (텔레그램 setparam)
  reset_params()    섹션(또는 전체)을 코드 기본값으로 저장 → reload
검증: 기본값과 같은 형식(정수·실수·같은 길이의 오름차순 구간) · 유한한 수 · 기본값의 부호 유지(가점 ≥ 0, 감점 ≤ 0)
      · 기간·개수(DAYS·BINS·LOOKBACK·HITS·CONDITIONS·_MA)는 1 이상.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from utils.file_io import load_json, save_json

PARAMS_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "scoring_params.json"
_RECHECK_SEC = 1.0
_COUNT_MARKERS = ("DAYS", "BINS", "LOOKBACK", "HITS", "CONDITIONS", "_MA")


class ParamValidationError(ValueError):
    """임계값 검증 실패 — 메시지는 사용자에게 그대로 보여 줄 수 있는 문장."""


def _is_count(key: str) -> bool:
    return any(m in key.upper() for m in _COUNT_MARKERS)


def _number(key: str, default, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ParamValidationError(f"{key} 값 {value!r} 은(는) 숫자가 아닙니다")
    if not math.isfinite(value):
        raise ParamValidationError(f"{key} 값 {value!r} 은(는) 유한한 숫자가 아닙니다")
    if isinstance(default, int):
        if float(value) != int(value):
            raise ParamValidationError(f"{key} 는 정수여야 합니다 (입력 {value})")
        value = int(value)
    else:
        value = float(value)
    if default > 0 and value < 0:
        raise ParamValidationError(f"{key} 는 0 이상이어야 합니다 (기본값 {default} 과 부호가 다름, 입력 {value})")
    if default < 0 and value > 0:
        raise ParamValidationError(f"{key} 는 0 이하여야 합니다 (기본값 {default} 과 부호가 다름, 입력 {value})")
    if isinstance(default, int) and default > 0 and _is_count(key) and value < 1:
        raise ParamValidationError(f"{key} 는 기간·개수라 1 이상이어야 합니다 (입력 {value})")
    return value


def validate_value(key: str, default, value):
    """기본값 형식에 맞춘 값. 맞지 않으면 ParamValidationError."""
    if isinstance(default, tuple):
        if not isinstance(value, (list, tuple)) or len(value) != len(default):
            raise ParamValidationError(f"{key} 는 숫자 {len(default)}개 구간이어야 합니다 (입력 {value!r})")
        out = tuple(_number(key, d, v) for d, v in zip(default, value))
        if any(a > b for a, b in zip(out, out[1:])):
            raise ParamValidationError(f"{key} 구간은 오름차순이어야 합니다 (입력 {list(out)})")
        return out
    return _number(key, default, value)


def _to_json(value):
    return list(value) if isinstance(value, tuple) else value


class ScoringParams:
    """한 모듈의 전략 임계값. 생성 시 JSON 섹션(data)을 읽어 키마다 속성으로 할당 — 잘못된 키는 기본값 + errors."""

    def __init__(self, section: str, defaults: dict, data: dict | None = None) -> None:
        self.section = section
        self.defaults = dict(defaults)
        self.errors: list[str] = []
        raw = data if isinstance(data, dict) else {}
        for key, default in self.defaults.items():
            value = default
            if key in raw:
                try:
                    value = validate_value(key, default, raw[key])
                except ParamValidationError as exc:
                    self.errors.append(str(exc))
            setattr(self, key, value)
        for key in raw:
            if key not in self.defaults and not str(key).startswith("_"):
                self.errors.append(f"{key} 는 {section} 에 없는 임계값입니다 (무시)")

    def values(self) -> dict:
        return {k: getattr(self, k) for k in self.defaults}

    def overridden(self) -> dict:
        """기본값과 다른 키 → (기본값, 현재 값)."""
        return {k: (d, getattr(self, k)) for k, d in self.defaults.items() if getattr(self, k) != d}


@dataclass
class _Binding:
    namespace: dict
    defaults: dict
    derive: Callable[[dict], None] | None
    params: ScoringParams


_lock = threading.RLock()
_registry: dict[str, _Binding] = {}
_state = {"mtime": None, "checked": 0.0, "version": 0}


def version() -> int:
    """reload 할 때마다 1 증가 — 캐시를 가진 모듈이 임계값 변경을 알아차리는 용도."""
    return _state["version"]


def _mtime() -> float | None:
    try:
        return os.stat(PARAMS_FILE).st_mtime
    except OSError:
        return None


def _apply(binding: _Binding, params: ScoringParams) -> None:
    for err in params.errors:
        print(f"[config_loader] {params.section}: {err} → 기본값 사용", flush=True)
    binding.namespace.update(params.values())
    binding.namespace["PARAMS"] = params
    binding.params = params
    if binding.derive:
        binding.derive(binding.namespace)


# 섹션 별칭 — 브리핑/문서의 market_analysis ≈ 모듈 market_analyzer
# (짧은 약칭 market/recm 은 resolve 전용 · JSON 저장 키로 쓰지 않음)
_SECTION_ALIASES = {
    "market_analysis": "market_analyzer",
    "market": "market_analyzer",
    "recm": "recm_scoring",
}
_PERSIST_ALIASES = frozenset({"market_analysis"})  # scoring_params.json 에 미러할 별칭


def _merged_section_data(data: dict, section: str, defaults: dict) -> dict:
    """본 섹션 + 별칭(market_analysis 등)을 합친다. 별칭이 있으면 덮어쓴다."""
    base = data.get(section) if isinstance(data.get(section), dict) else {}
    merged = {**{k: _to_json(v) for k, v in defaults.items()}, **base}
    for alias, canon in _SECTION_ALIASES.items():
        if canon != section:
            continue
        extra = data.get(alias)
        if isinstance(extra, dict):
            merged = {**merged, **{k: v for k, v in extra.items() if not str(k).startswith("_")}}
    return merged


def bind(section: str, namespace: dict, keys: Iterable[str], *, derive: Callable[[dict], None] | None = None) -> ScoringParams:
    """모듈 상수(namespace[key] = 코드 기본값)를 JSON 값으로 교체하고 등록. 파일에 섹션이 없으면 기본값으로 채워 저장."""
    with _lock:
        defaults = {k: namespace[k] for k in keys}
        data = load_json(PARAMS_FILE)
        section_data = _merged_section_data(data, section, defaults)
        # 본 섹션·별칭 모두 기본 키를 갖추게 저장 (브리핑의 market_analysis 포함)
        to_save = dict(data)
        need_save = False
        alias_keys = [a for a, c in _SECTION_ALIASES.items() if c == section and a in _PERSIST_ALIASES]
        for store_key in (section, *alias_keys):
            cur = to_save.get(store_key) if isinstance(to_save.get(store_key), dict) else {}
            filled = {**{k: _to_json(v) for k, v in defaults.items()}, **cur}
            if cur != filled or store_key not in to_save:
                to_save[store_key] = filled
                need_save = True
        if need_save and PARAMS_FILE.parent.is_dir():
            save_json(PARAMS_FILE, to_save)
            section_data = _merged_section_data(to_save, section, defaults)
        params = ScoringParams(section, defaults, section_data)
        binding = _Binding(namespace, defaults, derive, params)
        _apply(binding, params)
        _registry[section] = binding
        _state["mtime"], _state["checked"] = _mtime(), time.monotonic()
        return params


def sections() -> dict[str, ScoringParams]:
    with _lock:
        return {s: b.params for s, b in _registry.items()}


def reload_params() -> dict[str, dict[str, tuple]]:
    """파일을 다시 읽어 등록된 모든 모듈 상수 교체. 바뀐 키만 {섹션: {키: (이전, 이후)}}."""
    with _lock:
        data = load_json(PARAMS_FILE)
        changes: dict[str, dict[str, tuple]] = {}
        for section, binding in _registry.items():
            before = binding.params.values()
            raw = _merged_section_data(data, section, binding.defaults)
            params = ScoringParams(section, binding.defaults, raw)
            _apply(binding, params)
            diff = {k: (before[k], v) for k, v in params.values().items() if before[k] != v}
            if diff:
                changes[section] = diff
        _state["mtime"], _state["checked"] = _mtime(), time.monotonic()
        if changes:
            _state["version"] += 1
    if changes:
        print(f"[config_loader] 임계값 다시 읽음: {changes}", flush=True)
    return changes


def maybe_reload() -> bool:
    """scoring_params.json 수정 시각이 바뀌었으면 reload (확인은 최대 _RECHECK_SEC 에 한 번). 다시 읽었으면 True."""
    now = time.monotonic()
    with _lock:
        if now - _state["checked"] < _RECHECK_SEC:
            return False
        _state["checked"] = now
        if _mtime() == _state["mtime"]:
            return False
    reload_params()
    return True


def canonical_section(name: str) -> str:
    key = name.strip().lower()
    return _SECTION_ALIASES.get(key, key)


def same_section(section: str, name: str) -> bool:
    """recm_scoring ← 'recm_scoring' · 'recm' · market_analyzer ← 'market_analysis'."""
    return canonical_section(section) == canonical_section(name)


def resolve(target: str) -> tuple[str, str]:
    """'섹션.키' 또는 '키'(한 섹션에만 있을 때) → (섹션, 키). 대소문자 무시."""
    section, _, key = target.strip().rpartition(".")
    key = key.upper()
    with _lock:
        if section:
            matches = [s for s in _registry if same_section(s, section)]
            if not matches:
                raise ParamValidationError(f"알 수 없는 섹션 '{section}' (사용 가능: {', '.join(_registry)})")
            if key not in _registry[matches[0]].defaults:
                raise ParamValidationError(f"{matches[0]} 에 '{key}' 임계값이 없습니다")
            return matches[0], key
        owners = [s for s, b in _registry.items() if key in b.defaults]
    if not owners:
        raise ParamValidationError(f"'{key}' 임계값이 없습니다 (params 로 목록 확인)")
    if len(owners) > 1:
        raise ParamValidationError(f"'{key}' 는 {', '.join(owners)} 에 모두 있습니다 — 섹션.키 로 지정하세요")
    return owners[0], key


def parse_value(default, raw: str):
    """텔레그램 입력 '2.5' · '15,25' · '15~25' → 숫자 또는 리스트 (검증은 validate_value)."""
    text = raw.strip()
    if isinstance(default, tuple):
        parts = [p for p in text.replace("~", ",").replace("/", ",").split(",") if p.strip()]
        try:
            return [float(p) for p in parts]
        except ValueError:
            raise ParamValidationError(f"'{raw}' 은(는) 숫자 구간이 아닙니다 (예: 15,25)") from None
    try:
        return float(text)
    except ValueError:
        raise ParamValidationError(f"'{raw}' 은(는) 숫자가 아닙니다") from None


def set_param(target: str, raw: str) -> tuple[str, str, object, object]:
    """임계값 1개 변경 → (섹션, 키, 이전, 이후). 검증 실패·저장 실패면 ParamValidationError (아무것도 바꾸지 않음)."""
    section, key = resolve(target)
    with _lock:
        binding = _registry[section]
        value = validate_value(key, binding.defaults[key], parse_value(binding.defaults[key], raw))
        before = getattr(binding.params, key)
        data = load_json(PARAMS_FILE)
        block = data.get(section) if isinstance(data.get(section), dict) else {}
        if not save_json(PARAMS_FILE, {**data, section: {**block, key: _to_json(value)}}):
            raise ParamValidationError(f"{PARAMS_FILE.name} 저장 실패 — 변경하지 않았습니다")
        reload_params()
        return section, key, before, getattr(binding.params, key)


def reset_params(section: str | None = None) -> dict[str, dict[str, tuple]]:
    """섹션(없으면 전체) 을 코드 기본값으로 저장 → reload. 바뀐 키 반환."""
    with _lock:
        targets = [s for s in _registry if section is None or same_section(s, section)]
        if section is not None and not targets:
            raise ParamValidationError(f"알 수 없는 섹션 '{section}' (사용 가능: {', '.join(_registry)})")
        data = load_json(PARAMS_FILE)
        for s in targets:
            data[s] = {k: _to_json(v) for k, v in _registry[s].defaults.items()}
        if not save_json(PARAMS_FILE, data):
            raise ParamValidationError(f"{PARAMS_FILE.name} 저장 실패 — 변경하지 않았습니다")
        return reload_params()
