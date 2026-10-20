"""weight · setweight — 종합 점수 가중치 조회·변경 (재시작 없이 즉시 반영 · settings.json 저장).

  weight                                         현재 가중치
  setweight flow=55 chart=25 sector=5 market=5 liquidity=5 event=5
  setweight chart=30 liquidity=0                 일부만 (나머지는 현재 값 유지, 합계 100 이어야 반영)
  setweight reset                                기본값(55/25/5/5/5/5) 복원
  키: flow(supply·수급) · chart(차트) · sector(섹터) · market(시황) · liquidity(유동성) · event(catalyst·재료)
  값: % (55 또는 55%). 여섯 항목을 모두 0~1 로 주고 합이 1 이면 비율로도 받는다 (flow=0.55 …).
검증(알 수 없는 키·중복·숫자 아님·0~100 밖·합계 ≠ 100)에 걸리면 메모리·파일 모두 바꾸지 않고 사유를 회신한다.
"""

from __future__ import annotations

import math
import re

from trading.weight_config import (
    AUX_KEYS,
    DEFAULT_WEIGHTS,
    WEIGHT_LABELS,
    WeightValidationError,
    weight_manager,
)

_ALIASES = {
    "flow": "supply", "supply": "supply", "수급": "supply",
    "chart": "chart", "차트": "chart",
    "sector": "sector", "섹터": "sector",
    "market": "market", "시황": "market",
    "liquidity": "liquidity", "유동성": "liquidity",
    "event": "event", "catalyst": "event", "재료": "event",
}
_PAIR = re.compile(r"([^\s=:,]+)\s*[=:]\s*([^\s,]+)")
_KEYS_HELP = "flow·chart·sector·market·liquidity·event (수급·차트·섹터·시황·유동성·재료)"
USAGE = (
    "사용법: setweight flow=55 chart=25 sector=5 market=5 liquidity=5 event=5\n"
    "  · 일부만: setweight chart=30 liquidity=0 (나머지는 현재 값 유지, 합계 100)\n"
    "  · 기본값 복원: setweight reset · 현재 값 보기: weight"
)
_SEP = "===================="


def _pct(value: float) -> str:
    pct = value * 100
    return f"{pct:.0f}%" if abs(pct - round(pct)) < 1e-6 else f"{pct:.2f}%"


def parse_weight_args(args: str) -> dict[str, float]:
    """'flow=55 chart=25 …' → {'supply': 0.55, …} (비율). 형식 오류는 WeightValidationError."""
    pairs = _PAIR.findall(args)
    leftover = _PAIR.sub(" ", args).replace(",", " ").strip()
    if leftover:
        raise WeightValidationError(f"형식 오류: '{leftover}' — '키=값' 형태로 입력하세요")
    if not pairs:
        raise WeightValidationError("변경할 가중치가 없습니다")
    values: dict[str, float] = {}
    for raw_key, raw_value in pairs:
        key = _ALIASES.get(raw_key.lower())
        if key is None:
            raise WeightValidationError(f"알 수 없는 항목 '{raw_key}' (사용 가능: {_KEYS_HELP})")
        if key in values:
            raise WeightValidationError(f"{WEIGHT_LABELS[key]} 항목이 두 번 입력됐습니다")
        try:
            values[key] = float(raw_value.rstrip("%"))
        except ValueError:
            raise WeightValidationError(f"{WEIGHT_LABELS[key]} 값 '{raw_value}' 은(는) 숫자가 아닙니다") from None
    fraction = (
        len(values) == len(DEFAULT_WEIGHTS)
        and all(0 <= v <= 1 for v in values.values())
        and math.isclose(sum(values.values()), 1.0, abs_tol=1e-9)
    )
    return values if fraction else {k: v / 100 for k, v in values.items()}


def _rows(before: dict[str, float], after: dict[str, float] | None = None) -> list[str]:
    lines = []
    for key in DEFAULT_WEIGHTS:
        label = WEIGHT_LABELS[key]
        if after is None:
            lines.append(f"* {label}: {_pct(before[key])}")
            continue
        delta = (after[key] - before[key]) * 100
        change = f"{_pct(before[key])} -> {_pct(after[key])} ({delta:+.0f}%p)" if abs(delta) > 1e-6 else f"{_pct(after[key])} (변경 없음)"
        lines.append(f"* {label}: {change}")
    final = after or before
    aux = " -> ".join(_pct(sum(w[k] for k in AUX_KEYS)) for w in ([before, after] if after else [before]))
    lines.append(f"* 환경·재료 묶음 ({'·'.join(WEIGHT_LABELS[k] for k in AUX_KEYS)}): {aux}")
    lines.append(f"* 합계: {_pct(sum(final.values()))}")
    return lines


def _show() -> str:
    manager = weight_manager()
    weights = manager.get()
    return "\n".join(
        [
            _SEP,
            f"[1] 종합 점수 가중치 (현재 적용 중 · 출처 {manager.source})",
            _SEP,
            *_rows(weights),
            "> 변경: setweight flow=55 chart=25 sector=5 market=5 liquidity=5 event=5 (일부만 입력 가능 · 합계 100)",
        ]
    )


def _reject(reason: str, attempted: dict[str, float] | None = None) -> str:
    lines = [f"[ERR] 가중치 변경 거부 — {reason}"]
    if attempted is not None:
        lines += ["", "[입력 기준 가중치]", *_rows(attempted)]
    lines += ["> 메모리·설정 파일 모두 변경하지 않았습니다.", "", USAGE]
    return "\n".join(lines)


def _applied(title: str, before: dict[str, float], after: dict[str, float]) -> str:
    return "\n".join(
        [
            _SEP,
            f"[1] {title}",
            _SEP,
            *_rows(before, after),
            "> 다음 점수 계산부터 즉시 적용 (재시작 불필요) · config/data/settings.json 저장 — 재시작 후에도 유지",
        ]
    )


def handle_weight(command: str) -> str:
    text = command.strip().lstrip("/")
    head, _, args = text.partition(" ")
    args = args.strip()
    if head.lower() in ("weight", "weights") and not args:
        return _show()
    if not args:
        return _show() + "\n\n" + USAGE
    manager = weight_manager()
    if args.lower() in ("reset", "default", "기본값"):
        before, after = manager.reset()
        return _applied("종합 점수 가중치 기본값 복원", before, after)
    try:
        changes = parse_weight_args(args)
    except WeightValidationError as exc:
        return _reject(str(exc))
    attempted = {**manager.get(), **changes}
    try:
        before, after = manager.update(changes)
    except WeightValidationError as exc:
        return _reject(str(exc), attempted)
    return _applied("종합 점수 가중치 변경 완료 (Hot-Reload)", before, after)
