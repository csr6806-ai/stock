"""고도화·점검 제안/개발 이력 — 중복 제안 방지용."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
BRIEFING_PATH = _ROOT / "logs" / "review" / "daily_briefing.jsonl"
IMPLEMENT_PATH = _ROOT / "logs" / "review" / "elevate_implement.jsonl"
PROPOSAL_PATH = _ROOT / "logs" / "review" / "elevate_proposals.jsonl"

_TOKEN = re.compile(r"[0-9A-Za-z가-힣]{2,}")
_STOP = frozenset(
    {
        "고도화",
        "개선",
        "제안",
        "개발",
        "시스템",
        "매매",
        "기능",
        "로직",
        "추가",
        "수정",
        "반영",
        "기반",
        "관련",
        "위한",
        "통해",
        "있는",
        "없는",
        "및",
        "등",
    }
)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                out.append(row)
    except OSError:
        return []
    return out


def _append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN.findall(text or "") if t not in _STOP and len(t) >= 2}


def similarity(a: str, b: str) -> float:
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    return inter / max(len(ta | tb), 1)


def _since_iso(days: int) -> str:
    return f"{date.today() - timedelta(days=max(1, days)):%Y-%m-%d}"


def load_briefing_topics(days: int = 30, *, max_items: int = 40) -> list[dict]:
    """점검(daily_briefing) 매매 복기·개발 개선 제안 이력."""
    since = _since_iso(days)
    out: list[dict] = []
    for row in _read_jsonl(BRIEFING_PATH):
        d = str(row.get("date") or row.get("generated_at") or "")[:10]
        if d and d < since:
            continue
        review = str(row.get("review_topic") or "").strip()
        improve = str(row.get("improve_target") or "").strip()
        solution = str(row.get("improve_solution") or "").strip()
        if review:
            out.append(
                {
                    "source": "daily_briefing",
                    "date": d,
                    "kind": "review",
                    "title": review,
                    "summary": str(row.get("developer") or "")[:120],
                }
            )
        if improve or solution:
            out.append(
                {
                    "source": "daily_briefing",
                    "date": d,
                    "kind": "improve",
                    "title": improve or solution[:80],
                    "summary": solution[:160],
                    "type": str(row.get("improve_type") or ""),
                }
            )
    return out[-max_items:]


def load_elevate_implementations(days: int = 60, *, max_items: int = 40) -> list[dict]:
    """승인 후 고도화 개발 시도/완료 이력."""
    since = _since_iso(days)
    out: list[dict] = []
    for row in _read_jsonl(IMPLEMENT_PATH):
        at = str(row.get("at") or "")[:10]
        if at and at < since:
            continue
        prop = row.get("proposal") if isinstance(row.get("proposal"), dict) else {}
        title = str(prop.get("title") or row.get("title") or "").strip()
        if not title:
            continue
        out.append(
            {
                "source": "elevate_implement",
                "date": at,
                "kind": "implemented" if row.get("ok") else "implement_failed",
                "title": title,
                "summary": str(prop.get("summary") or "")[:160],
                "ok": bool(row.get("ok")),
                "applied": row.get("applied") or [],
            }
        )
    return out[-max_items:]


def load_elevate_proposals(days: int = 30, *, max_items: int = 50) -> list[dict]:
    """텔레그램에 보낸 고도화 제안(승인·거절·만료 포함)."""
    since = _since_iso(days)
    out: list[dict] = []
    for row in _read_jsonl(PROPOSAL_PATH):
        at = str(row.get("at") or row.get("created_at") or "")[:10]
        if at and at < since:
            continue
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        out.append(
            {
                "source": "elevate_proposal",
                "date": at,
                "kind": str(row.get("status") or "proposed"),
                "title": title,
                "summary": str(row.get("summary") or "")[:160],
                "lane": str(row.get("lane") or ""),
            }
        )
    return out[-max_items:]


def load_changelog_titles(days: int = 30, max_entries: int = 25) -> list[dict]:
    from utils import changelog

    entries = changelog.briefing_entries(days=days, max_entries=max_entries)
    out: list[dict] = []
    for e in entries:
        title = str(e.get("title") or "").strip()
        if not title:
            continue
        out.append(
            {
                "source": "changelog",
                "date": str(e.get("at") or e.get("date") or "")[:10],
                "kind": "code_change",
                "title": title,
                "summary": str(e.get("summary") or "")[:160],
                "id": e.get("id"),
            }
        )
    return out


def collect_avoid_history(
    *,
    history_days: int = 30,
    changelog_days: int = 30,
    changelog_max: int = 25,
) -> dict:
    """LLM 입력용 이력 묶음 + 평탄한 avoid 목록."""
    briefing = load_briefing_topics(history_days)
    elev_impl = load_elevate_implementations(max(history_days, 60))
    elev_prop = load_elevate_proposals(history_days)
    changes = load_changelog_titles(changelog_days, changelog_max)
    avoid = [*elev_impl, *elev_prop, *briefing, *changes]
    # title 기준 최근 우선 중복 제거
    seen: set[str] = set()
    uniq: list[dict] = []
    for item in reversed(avoid):
        key = re.sub(r"\s+", "", item["title"].lower())
        if not key or key in seen:
            continue
        seen.add(key)
        uniq.append(item)
    uniq.reverse()
    return {
        "daily_briefing_topics": briefing[-20:],
        "elevate_implementations": elev_impl[-20:],
        "elevate_proposals": elev_prop[-30:],
        "recent_code_changes": changes[-20:],
        "avoid_titles": [u["title"] for u in uniq[-40:]],
        "counts": {
            "briefing": len(briefing),
            "elevate_implement": len(elev_impl),
            "elevate_proposal": len(elev_prop),
            "changelog": len(changes),
            "avoid_unique": len(uniq),
        },
    }


def find_duplicate(
    title: str,
    summary: str = "",
    *,
    history: dict | None = None,
    threshold: float = 0.45,
) -> dict | None:
    """title(+summary)이 기존 이력과 유사하면 해당 항목 반환."""
    hist = history or collect_avoid_history()
    probe = f"{title} {summary}".strip()
    best: dict | None = None
    best_score = 0.0
    for bucket in (
        hist.get("elevate_implementations") or [],
        hist.get("elevate_proposals") or [],
        hist.get("daily_briefing_topics") or [],
        hist.get("recent_code_changes") or [],
    ):
        for item in bucket:
            score = max(
                similarity(title, str(item.get("title") or "")),
                similarity(probe, f"{item.get('title', '')} {item.get('summary', '')}"),
            )
            # 완전 포함도 중복
            t = str(item.get("title") or "")
            if t and (t in title or title in t) and len(title) >= 8 and len(t) >= 8:
                score = max(score, 0.7)
            if score > best_score:
                best_score = score
                best = {**item, "similarity": round(score, 3)}
    if best is not None and best_score >= threshold:
        return best
    return None


def record_proposal(
    *,
    lane: str,
    title: str,
    summary: str,
    outline: str = "",
    status: str = "proposed",
    slot: str = "",
    expert: dict | None = None,
) -> None:
    _append_jsonl(
        PROPOSAL_PATH,
        {
            "at": datetime.now().isoformat(timespec="seconds"),
            "lane": lane,
            "slot": slot,
            "title": title,
            "summary": summary,
            "outline": (outline or "")[:500],
            "status": status,
            "expert": expert or {},
        },
    )


def evidence_suffix(history: dict) -> str:
    c = history.get("counts") or {}
    return (
        f" · 점검제안 {c.get('briefing', 0)} · 고도화제안 {c.get('elevate_proposal', 0)}"
        f" · 고도화개발 {c.get('elevate_implement', 0)} · 변경이력 {c.get('changelog', 0)}"
    )
