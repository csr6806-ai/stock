"""정기 개선 진단 — 기존 기능 회귀·런타임 오류·구현 실패를 모아 브리핑 입력으로 제공한다."""

from __future__ import annotations

import py_compile
import tempfile
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

# Auto Buy·브리핑·고도화·스케줄러 등 장중 핵심 모듈
_SMOKE_MODULES = (
    "trading/auto_buy.py",
    "trading/recm_scoring.py",
    "trading/portfolio_risk.py",
    "trading/entry_guard.py",
    "utils/formatters.py",
    "utils/indicators.py",
    "telegram/daily_reviewer.py",
    "telegram/elevate_implementer.py",
    "telegram/exit_scheduler.py",
)


def _recent_implement_failures(*, days: int = 7, max_items: int = 10) -> list[dict]:
    path = _ROOT / "logs" / "review" / "elevate_implement.jsonl"
    if not path.is_file():
        return []
    from datetime import date, timedelta

    since = f"{date.today() - timedelta(days=max(1, days)):%Y-%m-%d}"
    out: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            import json

            row = json.loads(line)
        except Exception:
            continue
        if not isinstance(row, dict) or row.get("ok") is not False:
            continue
        at = str(row.get("at") or "")
        if at[:10] < since:
            continue
        prop = row.get("proposal") if isinstance(row.get("proposal"), dict) else {}
        out.append(
            {
                "at": at,
                "title": str(prop.get("title") or "")[:80],
                "error": str(row.get("error") or "; ".join(row.get("errors") or []) or "실패")[:200],
            }
        )
    return out[-max_items:]


def _py_compile_smoke() -> list[dict]:
    """핵심 소스 문법 검사 — 깨진 배포·부분 패치 감지."""
    bad: list[dict] = []
    for rel in _SMOKE_MODULES:
        path = _ROOT / rel
        if not path.is_file():
            bad.append({"path": rel, "error": "파일 없음"})
            continue
        try:
            with tempfile.NamedTemporaryFile(suffix=".pyc", delete=True) as tmp:
                py_compile.compile(str(path), cfile=tmp.name, doraise=True)
        except py_compile.PyCompileError as exc:
            bad.append({"path": rel, "error": str(exc)[:200]})
        except OSError as exc:
            bad.append({"path": rel, "error": str(exc)[:200]})
    return bad


def collect_runtime_health(*, days: int = 3, max_events: int = 30) -> dict:
    """브리핑 LLM 입력용 진단 스냅샷.

    needs_fix=True 이면 오류·회귀가 있어 자동 패치 후보.
    """
    from utils.ops_events import load_ops_events

    events = load_ops_events(days=days, max_items=max_events)
    errors = [e for e in events if str(e.get("level") or "error").lower() in ("error", "critical", "fail")]
    implement_fails = _recent_implement_failures(days=max(days, 7))
    compile_errors = _py_compile_smoke()

    by_source: dict[str, int] = {}
    for e in errors:
        src = str(e.get("source") or "?")
        by_source[src] = by_source.get(src, 0) + 1

    needs_fix = bool(errors or compile_errors)
    severity = "ok"
    if compile_errors:
        severity = "critical"
    elif len(errors) >= 3:
        severity = "high"
    elif errors or implement_fails:
        severity = "warn"

    summary_parts: list[str] = []
    if errors:
        summary_parts.append(f"운영 오류 {len(errors)}건")
        top = sorted(by_source.items(), key=lambda x: -x[1])[:3]
        if top:
            summary_parts.append("출처 " + ", ".join(f"{k}×{v}" for k, v in top))
    if compile_errors:
        summary_parts.append(f"문법 오류 {len(compile_errors)}파일")
    if implement_fails:
        summary_parts.append(f"자동패치 실패 {len(implement_fails)}건")
    if not summary_parts:
        summary_parts.append("최근 운영 오류 없음")

    return {
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "days": days,
        "severity": severity,
        "needs_fix": needs_fix,
        "summary": " · ".join(summary_parts),
        "ops_error_count": len(errors),
        "ops_errors_by_source": by_source,
        "recent_ops_errors": errors[-15:],
        "compile_errors": compile_errors,
        "implement_failures": implement_fails,
        "smoke_modules": list(_SMOKE_MODULES),
    }
