"""종합 점수 가중치 동적 관리 (Hot-Reload) — 재시작 없이 텔레그램 setweight 명령으로 변경.

  저장 위치: config/data/settings.json 의 total_score.weights (없으면 settings-default.json → 코드 기본값)
  메모리 캐시 + 파일 수정 시각(mtime) 감시(최대 1초 간격) → 텔레그램 변경·파일 직접 수정·설정 초기화 모두
  다음 점수 계산부터 반영. total_score.calculate_total_score 가 호출될 때마다 get() 으로 최신 값을 읽는다.
  변경은 검증(6개 키 · 각 0~100% · 합계 100%)을 통과할 때만 메모리와 파일에 함께 반영 (실패하면 둘 다 그대로).
  파일 쓰기는 임시 파일 → replace 로 원자적 처리.
"""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path

from utils.helpers import format_ratio_pct as _pct

_DATA_DIR = Path(__file__).resolve().parent.parent / "config" / "data"
SETTINGS_FILE = _DATA_DIR / "settings.json"
DEFAULT_FILE = _DATA_DIR / "settings-default.json"

DEFAULT_WEIGHTS: dict[str, float] = {
    "supply": 0.55,
    "chart": 0.25,
    "sector": 0.05,
    "market": 0.05,
    "liquidity": 0.05,
    "event": 0.05,
}
WEIGHT_LABELS: dict[str, str] = {
    "supply": "수급",
    "chart": "차트",
    "sector": "섹터",
    "market": "시황",
    "liquidity": "유동성",
    "event": "재료",
}
AUX_KEYS = ("sector", "market", "liquidity", "event")  # 환경·재료 종합으로 묶는 항목
WEIGHT_TOL = 1e-9
_RECHECK_SEC = 1.0
REGIME_KEYS = ("bull", "sideways", "bear", "panic")
DEFAULT_REGIME_WEIGHT_PROFILES: dict[str, dict[str, float]] = {
    "bull": {"supply": 0.48, "chart": 0.24, "sector": 0.10, "market": 0.04, "liquidity": 0.06, "event": 0.08},
    "sideways": dict(DEFAULT_WEIGHTS),
    "bear": {"supply": 0.42, "chart": 0.23, "sector": 0.05, "market": 0.15, "liquidity": 0.09, "event": 0.06},
    "panic": {"supply": 0.32, "chart": 0.20, "sector": 0.05, "market": 0.25, "liquidity": 0.13, "event": 0.05},
}
DEFAULT_WEIGHT_BOUNDS: dict[str, tuple[float, float]] = {
    "supply": (0.25, 0.70),
    "chart": (0.15, 0.45),
    "sector": (0.00, 0.20),
    "market": (0.00, 0.30),
    "liquidity": (0.00, 0.20),
    "event": (0.00, 0.20),
}
_REGIME_WARNED: set[str] = set()


class WeightValidationError(ValueError):
    """가중치 검증 실패 — 메시지는 사용자에게 그대로 보여 줄 수 있는 문장."""


def validate_weights(
    weights: dict, *, bounds: dict[str, tuple[float, float]] | None = None
) -> dict[str, float]:
    """키가 DEFAULT_WEIGHTS 와 정확히 같고 각 0~1, 합계 1.0 이면 float dict, 아니면 WeightValidationError.
    bounds 가 있으면 항목별 상·하한도 검사한다 (bounds=None 이면 기존과 동일)."""
    keys = set(weights)
    expected = set(DEFAULT_WEIGHTS)
    if keys != expected:
        missing = [WEIGHT_LABELS.get(k, k) for k in DEFAULT_WEIGHTS if k not in keys]
        extra = sorted(keys - expected)
        raise WeightValidationError(f"가중치 항목 불일치 (누락 {missing}, 알 수 없음 {extra})")
    out: dict[str, float] = {}
    for key in DEFAULT_WEIGHTS:
        try:
            value = float(weights[key])
        except (TypeError, ValueError) as exc:
            raise WeightValidationError(f"{WEIGHT_LABELS[key]} 가중치가 숫자가 아닙니다: {weights[key]!r}") from exc
        if math.isnan(value) or not 0.0 <= value <= 1.0:
            raise WeightValidationError(f"{WEIGHT_LABELS[key]} 가중치 {_pct(value)} 는 0~100% 범위를 벗어납니다")
        out[key] = value
    total = sum(out.values())
    if not math.isclose(total, 1.0, abs_tol=WEIGHT_TOL):
        raise WeightValidationError(f"가중치 총합이 100%가 아닙니다 (현재 합계: {_pct(total)})")
    if bounds:
        for key in DEFAULT_WEIGHTS:
            pair = bounds.get(key)
            if not pair:
                continue
            try:
                lo, hi = float(pair[0]), float(pair[1])
            except (TypeError, ValueError, IndexError):
                continue
            value = out[key]
            if value + WEIGHT_TOL < lo or value - WEIGHT_TOL > hi:
                raise WeightValidationError(
                    f"{WEIGHT_LABELS[key]} 가중치 {_pct(value)} 는 허용 범위({_pct(lo)}~{_pct(hi)})를 벗어납니다"
                )
    return out


validate_weights(DEFAULT_WEIGHTS)


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _weights_in(data: dict) -> dict | None:
    block = data.get("total_score")
    weights = block.get("weights") if isinstance(block, dict) else None
    return dict(weights) if isinstance(weights, dict) else None


def _total_score_block(settings_file: Path, default_file: Path) -> dict:
    merged: dict = {}
    for path in (default_file, settings_file):
        block = _read_json(path).get("total_score")
        if isinstance(block, dict):
            merged.update(block)
    return merged


def _parse_bounds(raw: object) -> dict[str, tuple[float, float]]:
    if not isinstance(raw, dict):
        return dict(DEFAULT_WEIGHT_BOUNDS)
    out: dict[str, tuple[float, float]] = {}
    for key, default in DEFAULT_WEIGHT_BOUNDS.items():
        pair = raw.get(key, default)
        try:
            lo, hi = float(pair[0]), float(pair[1])  # type: ignore[index]
        except (TypeError, ValueError, IndexError):
            lo, hi = default
        out[key] = (lo, hi)
    return out


def _finite_market(market_100: int | float | None) -> float | None:
    if market_100 is None:
        return None
    try:
        value = float(market_100)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return value


def normalize_regime_key(
    regime_label: str = "", *, market_100: int | float | None = None, panic: bool = False
) -> str:
    """국면 라벨·시황 점수 → bull/sideways/bear/panic/default."""
    if panic:
        return "panic"
    label = " ".join(str(regime_label or "").upper().split())
    if label:
        if "PANIC" in label:
            return "panic"
        if "STRONG BULL" in label or "BULL" in label:
            return "bull"
        if "BEAR" in label:
            return "bear"
        if "SIDEWAYS" in label or "NEUTRAL" in label:
            return "sideways"
    mkt = _finite_market(market_100)
    if mkt is not None:
        block = _total_score_block(SETTINGS_FILE, DEFAULT_FILE)
        try:
            bull_cut = float(block.get("regime_weight_bull_market_100", 62))
        except (TypeError, ValueError):
            bull_cut = 62.0
        try:
            bear_cut = float(block.get("regime_weight_bear_market_100", 38))
        except (TypeError, ValueError):
            bear_cut = 38.0
        if mkt >= bull_cut:
            return "bull"
        if mkt <= bear_cut:
            return "bear"
        return "sideways"
    return "default"


class WeightConfigManager:
    """가중치 싱글톤. WeightConfigManager() 는 언제나 같은 인스턴스를 돌려준다.
    테스트는 isolated(경로) 로 싱글톤과 분리된 인스턴스를 만든다."""

    _instance: WeightConfigManager | None = None
    _instance_lock = threading.Lock()

    def __new__(cls) -> WeightConfigManager:
        with cls._instance_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst._setup(SETTINGS_FILE, DEFAULT_FILE)
                cls._instance = inst
            return cls._instance

    @classmethod
    def isolated(cls, settings_file: Path, default_file: Path | None = None) -> WeightConfigManager:
        inst = super().__new__(cls)
        inst._setup(Path(settings_file), Path(default_file) if default_file else Path(settings_file).with_name("_none.json"))
        return inst

    def _setup(self, settings_file: Path, default_file: Path) -> None:
        self.settings_file = settings_file
        self.default_file = default_file
        self._lock = threading.RLock()
        self._weights: dict[str, float] | None = None
        self._mtime: float | None = None
        self._checked = 0.0
        self.source = ""  # 현재 값의 출처 (settings.json / 기본값 / 기본값(설정 오류))
        self._cfg: dict = {}

    # -- 읽기 -------------------------------------------------------------

    def _file_mtime(self) -> float | None:
        try:
            return self.settings_file.stat().st_mtime
        except OSError:
            return None

    def _cfg_locked(self) -> dict:
        self._cfg = _total_score_block(self.settings_file, self.default_file)
        return self._cfg

    def _active_bounds_locked(self) -> dict[str, tuple[float, float]] | None:
        cfg = self._cfg or self._cfg_locked()
        if not bool(cfg.get("weight_bounds_enabled", True)):
            return None
        return _parse_bounds(cfg.get("weight_bounds"))

    def _load_locked(self) -> None:
        self._mtime = self._file_mtime()
        self._cfg_locked()
        raw = _weights_in(_read_json(self.settings_file))
        source = self.settings_file.name
        if raw is None:
            raw, source = _weights_in(_read_json(self.default_file)), "기본값"
        try:
            bounds = self._active_bounds_locked()
            self._weights = validate_weights(raw, bounds=bounds) if raw else dict(DEFAULT_WEIGHTS)
            self.source = source if raw else "기본값"
        except WeightValidationError as exc:
            print(f"[weight_config] {source} 가중치 오류 → 코드 기본값 사용: {exc}", flush=True)
            self._weights, self.source = dict(DEFAULT_WEIGHTS), "기본값(설정 오류)"

    def get(self) -> dict[str, float]:
        """최신 가중치 사본 (합 1.0). 파일이 바뀌었으면 다시 읽는다 (확인은 최대 1초에 한 번)."""
        with self._lock:
            now = time.monotonic()
            if self._weights is None or (now - self._checked >= _RECHECK_SEC and self._file_mtime() != self._mtime):
                self._load_locked()
            self._checked = now
            return dict(self._weights)

    # -- 변경 -------------------------------------------------------------

    def update(self, changes: dict[str, float]) -> tuple[dict[str, float], dict[str, float]]:
        """일부 또는 전체 변경 (비율 0~1). 빠진 항목은 현재 값 유지 → 합계 1.0 검증 → 메모리·파일 동시 반영.
        (이전, 이후) 반환. 검증 실패 시 WeightValidationError (아무것도 바꾸지 않음)."""
        unknown = sorted(set(changes) - set(DEFAULT_WEIGHTS))
        if unknown:
            raise WeightValidationError(f"알 수 없는 가중치 항목: {', '.join(unknown)}")
        with self._lock:
            before = self.get()
            after = validate_weights({**before, **changes}, bounds=self._active_bounds_locked())
            self._save_locked(after)
            self._weights, self.source = after, self.settings_file.name
            self._mtime, self._checked = self._file_mtime(), time.monotonic()
            self._cfg_locked()
        print(f"[weight_config] 가중치 변경 {before} → {after}", flush=True)
        return before, after

    def regime_weights_enabled(self) -> bool:
        with self._lock:
            self.get()
            return bool((self._cfg or {}).get("regime_weights_enabled", False))

    def missing_factor_redistribute(self) -> bool:
        with self._lock:
            self.get()
            return bool((self._cfg or {}).get("missing_factor_redistribute", False))

    def get_blended_for_regime(
        self, regime_label: str = "", *, market_100=None, panic: bool = False
    ) -> tuple[dict[str, float], str, float | None]:
        """명시 라벨·패닉은 이산 프로필. 라벨이 비면 market_100 경계에서 선형 보간."""
        self.get()
        if panic or str(regime_label or "").strip():
            key = normalize_regime_key(regime_label, market_100=market_100, panic=panic)
            weights, profile, _source = self.get_for_regime(key, force=True)
            return weights, profile, None
        mkt = _finite_market(market_100)
        block = self._cfg or {}
        try:
            band = max(0.0, float(block.get("regime_weight_blend_band", 4.0)))
        except (TypeError, ValueError):
            band = 4.0
        if mkt is None or band <= 0:
            key = normalize_regime_key("", market_100=market_100, panic=False)
            weights, profile, _source = self.get_for_regime(key, force=True)
            return weights, profile, 1.0 if key in ("bull", "bear") else 0.0
        try:
            bull_th = float(block.get("regime_weight_bull_market_100", 62))
        except (TypeError, ValueError):
            bull_th = 62.0
        try:
            bear_th = float(block.get("regime_weight_bear_market_100", 38))
        except (TypeError, ValueError):
            bear_th = 38.0
        side_w, _p, _s = self.get_for_regime("sideways", force=True)
        if bull_th - band <= mkt <= bull_th + band:
            alpha = (mkt - (bull_th - band)) / (2.0 * band)
            other, profile = self.get_for_regime("bull", force=True)[0], "bull"
        elif bear_th - band <= mkt <= bear_th + band:
            alpha = ((bear_th + band) - mkt) / (2.0 * band)
            other, profile = self.get_for_regime("bear", force=True)[0], "bear"
        elif mkt > bull_th + band:
            weights, profile, _source = self.get_for_regime("bull", force=True)
            return weights, profile, 1.0
        elif mkt < bear_th - band:
            weights, profile, _source = self.get_for_regime("bear", force=True)
            return weights, profile, 1.0
        else:
            return side_w, "sideways", 0.0
        alpha = max(0.0, min(1.0, alpha))
        blended = {k: (1.0 - alpha) * side_w[k] + alpha * other[k] for k in DEFAULT_WEIGHTS}
        total = sum(blended.values())
        if not math.isclose(total, 1.0, abs_tol=WEIGHT_TOL) and total > 0:
            blended = {k: blended[k] / total for k in DEFAULT_WEIGHTS}
        try:
            blended = validate_weights(blended, bounds=self._bounds_for_blend())
        except WeightValidationError:
            return side_w, "sideways", 0.0
        return blended, profile, round(alpha, 4)

    def _bounds_for_blend(self) -> dict[str, tuple[float, float]] | None:
        with self._lock:
            return self._active_bounds_locked()

    def get_for_regime(self, regime_key: str = "", *, force: bool = False) -> tuple[dict[str, float], str, str]:
        """국면 프로필 가중치. 비활성·미인식이면 기존 단일 가중치."""
        with self._lock:
            base = self.get()
            key = str(regime_key or "").strip().lower()
            enabled = force or bool((self._cfg or {}).get("regime_weights_enabled", False))
            if not enabled or key in ("", "default") or key not in REGIME_KEYS:
                return dict(base), "default", self.source
            profile, source = self._profile_locked(key)
            return dict(profile), key, source

    def _profile_locked(self, key: str) -> tuple[dict[str, float], str]:
        settings_block = _read_json(self.settings_file).get("total_score")
        default_block = _read_json(self.default_file).get("total_score")
        candidates: list[tuple[object, str]] = []
        if isinstance(settings_block, dict):
            weights = settings_block.get("regime_weights")
            if isinstance(weights, dict) and key in weights:
                candidates.append((weights.get(key), self.settings_file.name))
        if isinstance(default_block, dict):
            weights = default_block.get("regime_weights")
            if isinstance(weights, dict) and key in weights:
                candidates.append((weights.get(key), self.default_file.name if self.default_file.name else "기본값"))
        candidates.append((DEFAULT_REGIME_WEIGHT_PROFILES.get(key), "기본값"))
        bounds = self._active_bounds_locked()
        for raw, source in candidates:
            if not isinstance(raw, dict):
                continue
            try:
                return validate_weights(raw, bounds=bounds), source
            except WeightValidationError as exc:
                warn_key = f"{key}:{source}:{exc}"
                if warn_key not in _REGIME_WARNED:
                    _REGIME_WARNED.add(warn_key)
                    print(f"[weight_config] {source} {key} 프로필 오류 → 다음 후보: {exc}", flush=True)
        if self._weights is not None:
            return dict(self._weights), self.source
        return dict(DEFAULT_WEIGHTS), "기본값"

    def reset(self) -> tuple[dict[str, float], dict[str, float]]:
        return self.update(dict(DEFAULT_WEIGHTS))

    def _save_locked(self, weights: dict[str, float]) -> None:
        data = _read_json(self.settings_file)
        if not data and not self.settings_file.exists():
            data = _read_json(self.default_file)  # settings.json 이 없으면 기본 설정 전체를 복사해 만든다
        block = data.get("total_score") if isinstance(data.get("total_score"), dict) else {}
        data["total_score"] = {**block, "weights": {k: round(weights[k], 6) for k in DEFAULT_WEIGHTS}}
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.settings_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.settings_file)


def weight_manager() -> WeightConfigManager:
    return WeightConfigManager()


def current_weights() -> dict[str, float]:
    return WeightConfigManager().get()


def current_weights_for_regime(
    regime_label: str = "", *, market_100: int | float | None = None, panic: bool = False
) -> tuple[dict[str, float], str, str]:
    manager = WeightConfigManager()
    if not panic and not str(regime_label or "").strip() and market_100 is not None and manager.regime_weights_enabled():
        weights, profile, _alpha = manager.get_blended_for_regime("", market_100=market_100, panic=False)
        return weights, profile, manager.source
    key = normalize_regime_key(regime_label, market_100=market_100, panic=panic)
    return manager.get_for_regime(key)
