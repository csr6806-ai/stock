"""params · setparam — 전략 임계값 조회·변경 (재시작 없이 즉시 반영 · config/data/scoring_params.json 저장).

  params                          섹션별 임계값 수 · 기본값과 다른 값
  params {섹션}                   섹션 전체 (recm = recm_scoring · market = market_analyzer)
  params reload                   파일을 직접 고친 뒤 즉시 다시 읽기 (채점 시에도 1초 간격으로 자동 감지)
  setparam {섹션.키} {값}         예: setparam market.TREND_UP_PTS 12 · setparam OVERHEAT_GAP_PCT 15,25
  setparam {키}={값}              키가 한 섹션에만 있으면 섹션 생략 가능
  setparam reset [{섹션}]         코드 기본값 복원
검증(형식·부호·기간 1 이상·구간 오름차순)에 걸리면 파일·메모리 모두 바꾸지 않고 사유를 회신한다.
"""

from __future__ import annotations

from utils import config_loader as cl

_SEP = "===================="
USAGE = (
    "사용법: setparam {섹션.키} {값} (예: setparam market.TREND_UP_PTS 12 · setparam recm.OVERHEAT_GAP_PCT 15,25)\n"
    "  · 키가 한 섹션에만 있으면 섹션 생략: setparam LOW_REWARD_PENALTY=-8\n"
    "  · 기본값 복원: setparam reset [섹션] · 조회: params [섹션] · 파일 직접 수정 후: params reload"
)


def _fmt(value) -> str:
    if isinstance(value, tuple):
        return "~".join(_fmt(v) for v in value)
    return f"{value:g}" if isinstance(value, float) else str(value)


def _change_lines(changes: dict[str, dict[str, tuple]]) -> list[str]:
    if not changes:
        return ["* 변경 없음 (파일 값 = 현재 적용 값)"]
    return [f"* {section}.{key}: {_fmt(old)} -> {_fmt(new)}" for section, diff in changes.items() for key, (old, new) in diff.items()]


def _overview() -> str:
    lines = [_SEP, f"[1] 전략 임계값 ({cl.PARAMS_FILE.name} · 재시작 없이 다음 계산부터 반영)", _SEP]
    for section, params in cl.sections().items():
        changed = params.overridden()
        lines.append(f"* {section}: {len(params.values())}개 · 기본값과 다른 값 {len(changed)}개")
        lines += [f" - {key}: {_fmt(new)} (기본 {_fmt(default)})" for key, (default, new) in changed.items()]
        lines += [f" - [설정 오류] {err}" for err in params.errors]
    lines += [_SEP, "> 전체 보기: params {섹션} (recm · market) · 변경: setparam {섹션.키} {값}"]
    return "\n".join(lines)


def _section(name: str) -> str | None:
    match = next((s for s, p in cl.sections().items() if cl.same_section(s, name)), None)
    if match is None:
        return None
    params = cl.sections()[match]
    lines = [_SEP, f"[1] {match} 임계값 ({len(params.values())}개)", _SEP]
    for key, value in params.values().items():
        mark = f" (기본 {_fmt(params.defaults[key])})" if value != params.defaults[key] else ""
        lines.append(f"* {key} = {_fmt(value)}{mark}")
    lines.append(f"> 변경: setparam {match.split('_')[0]}.{{키}} {{값}}")
    return "\n".join(lines)


def _applied(title: str, changes: dict[str, dict[str, tuple]]) -> str:
    return "\n".join([_SEP, f"[1] {title}", _SEP, *_change_lines(changes),
                      f"> 다음 채점부터 즉시 적용 · config/data/{cl.PARAMS_FILE.name} 저장 — 재시작 후에도 유지"])


def _reject(reason: str) -> str:
    return "\n".join([f"[ERR] 임계값 변경 거부 — {reason}", "> 파일·메모리 모두 변경하지 않았습니다.", "", USAGE])


def handle_params(command: str) -> str:
    text = command.strip().lstrip("/")
    head, _, args = text.partition(" ")
    head, args = head.lower(), args.strip()
    if head in ("params", "param"):
        if not args:
            return _overview()
        if args.lower() == "reload":
            return _applied("임계값 다시 읽기 (scoring_params.json)", cl.reload_params())
        return _section(args) or _reject(f"알 수 없는 섹션 '{args}' (사용 가능: {', '.join(cl.sections())})")
    if not args:
        return _overview() + "\n\n" + USAGE
    first, _, rest = args.partition(" ")
    if first.lower() in ("reset", "default", "기본값"):
        try:
            return _applied("임계값 기본값 복원", cl.reset_params(rest.strip() or None))
        except cl.ParamValidationError as exc:
            return _reject(str(exc))
    target, value = (first.split("=", 1) if "=" in first else (first, rest.strip()))
    if not value:
        return _reject("값이 없습니다")
    try:
        section, key, before, after = cl.set_param(target, value)
    except cl.ParamValidationError as exc:
        return _reject(str(exc))
    return _applied("임계값 변경 완료 (Hot-Reload)", {section: {key: (before, after)}} if before != after else {})
