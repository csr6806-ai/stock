"""watch real anal Gemini 추가 고도화 — WR1 청산순위 · WR2 긴장 · WR3 익절사다리.

키움·한투 주문 API 호출 금지. 표시·체크리스트 순서·조언만.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from trading.position_action import (
    FULL_STOP,
    FULL_TAKE,
    HOLD,
    MISSED_STOP_EXIT,
    PARTIAL_TAKE,
    REDUCE,
    REBOUND_EXIT,
    STRONG_HOLD,
)
from utils.gemini import extract_text, is_quota_error, last_model_used, post_gemini

LOG = "[watch-real-gemini]"

_SELL_TENSION = {FULL_STOP, MISSED_STOP_EXIT, REDUCE, FULL_TAKE, PARTIAL_TAKE}
_HOLD_TENSION = {STRONG_HOLD, HOLD}
_WINNER_ACTIONS = {STRONG_HOLD, HOLD, FULL_TAKE, PARTIAL_TAKE, REDUCE}

_RANK_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "priority": {"type": "INTEGER"},
            "rationale": {"type": "STRING"},
        },
        "required": ["code", "priority", "rationale"],
    },
}

_TENSION_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "stance": {"type": "STRING", "enum": ["keep_rule", "caution", "favor_score"]},
            "rationale": {"type": "STRING"},
        },
        "required": ["code", "stance", "rationale"],
    },
}

_LADDER_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "ladder": {"type": "STRING"},
            "rationale": {"type": "STRING"},
        },
        "required": ["code", "ladder"],
    },
}


def rank_soft_exits(items: list, analysis, *, progress: Callable[[str], None] | None = None) -> list:
    """기회비용·긴급도 기준 soft-exit 목록 재정렬. fail-open = 원본 순서."""
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    mode = str(cfg.get("soft_exit_rank", "advisory") or "off").lower()
    if mode != "advisory" or len(items) < 2:
        return list(items)
    if progress:
        progress(f"[watch real] AI 소프트청산 우선순위 ({len(items)}건)")

    rows_by = {}
    for r in getattr(analysis, "rows", None) or []:
        h = r.position.holding
        rows_by[h.code] = {
            "code": h.code,
            "name": h.name or h.code,
            "pnl_pct": round(float(r.position.return_pct), 2),
            "weight": round(float(r.weight_pct), 2),
            "score": r.item.total if r.item is not None else None,
            "action": r.action.kind,
        }
    payload = []
    for it in items:
        base = rows_by.get(it.code, {})
        payload.append(
            {
                "code": it.code,
                "name": it.name,
                "tag": it.tag,
                "bullet": it.bullet[:80],
                "pnl_pct": it.pnl_pct,
                "weight": base.get("weight"),
                "score": base.get("score"),
                "action": base.get("action"),
            }
        )
    prompt = (
        "당신은 국내 주식 포트폴리오 매니저입니다. 타사 계좌 HTS 수동 청산 후보 JSON을 "
        "기회비용·손실 긴급도·비중 기준으로 실행 우선순위(priority 1=최우선)를 매기세요.\n"
        "주문 지시·신규 매수 금지. rationale 40자. JSON 배열만.\n\n"
        f"[후보]\n{json.dumps(payload, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _RANK_SCHEMA,
        },
    }
    try:
        out, error = post_gemini(body, log_tag="watch-real-rank")
        if error:
            print(f"{LOG} rank SKIP: {error}", flush=True)
            return list(items)
        text, err = extract_text(out)
        if err:
            print(f"{LOG} rank SKIP: {err}", flush=True)
            return list(items)
        data = json.loads(text or "[]")
    except Exception as exc:
        print(f"{LOG} rank: {exc}", flush=True)
        return list(items)

    prio: dict[str, tuple[int, str]] = {}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        if not code:
            continue
        try:
            pr = int(row.get("priority") or 99)
        except (TypeError, ValueError):
            pr = 99
        prio[code] = (pr, str(row.get("rationale") or "").strip()[:40])
    ranked = sorted(items, key=lambda it: (prio.get(it.code, (99, ""))[0], it.pnl_pct))
    for it in ranked:
        note = prio.get(it.code, (None, ""))[1]
        if note:
            it.rank_note = note
    return ranked


def _score_of(row) -> int | None:
    return int(row.item.total) if row.item is not None else None


def _tension_candidates(analysis) -> list[dict]:
    rules = analysis.rules
    hold_score = int(rules.hold_score)
    exit_score = int(rules.exit_score)
    out = []
    for r in analysis.rows:
        score = _score_of(r)
        kind = r.action.kind
        ret = float(r.position.return_pct)
        conflict = ""
        if kind in _SELL_TENSION and score is not None and score >= hold_score:
            conflict = "sell_vs_strong_score"
        elif kind in _HOLD_TENSION and score is not None and score < exit_score and ret < 0:
            conflict = "hold_vs_weak_score"
        elif kind == REBOUND_EXIT and score is not None and score >= hold_score:
            conflict = "rebound_vs_strong_score"
        if not conflict:
            continue
        h = r.position.holding
        out.append(
            {
                "code": h.code,
                "name": h.name or h.code,
                "return_pct": round(ret, 2),
                "weight": round(float(r.weight_pct), 2),
                "score": score,
                "action": kind,
                "action_tag": r.action.tag,
                "conflict": conflict,
                "hold_score": hold_score,
                "exit_score": exit_score,
            }
        )
    return out


def apply_action_tension(analysis, *, progress: Callable[[str], None] | None = None) -> None:
    """점수↔액션 긴장 — 표시만, kind 변경 금지."""
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    mode = str(cfg.get("action_tension", "advisory") or "off").lower()
    if mode != "advisory":
        analysis.tension_notes = {}
        analysis.tension_summary = ""
        return
    cands = _tension_candidates(analysis)
    if not cands:
        analysis.tension_notes = {}
        analysis.tension_summary = "점수↔액션 긴장: 대상 없음"
        return
    if progress:
        progress(f"[watch real] AI 점수↔액션 긴장 검토 ({len(cands)}종목)")
    prompt = (
        "당신은 퀀트+리스크 애널리스트입니다. 기계적 position_action 과 종합점수가 충돌하는 "
        "타사 계좌 종목을 비판하세요.\n"
        "stance: keep_rule(규칙 유지) / caution(신중) / favor_score(점수 쪽 무게).\n"
        "액션을 시스템에서 바꾸지 않습니다 — 조언만. rationale 40자. JSON 배열만.\n\n"
        f"[긴장]\n{json.dumps(cands, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _TENSION_SCHEMA,
        },
    }
    notes: dict[str, str] = {}
    try:
        out, error = post_gemini(body, log_tag="watch-real-tension")
        if error:
            msg = f"긴장 SKIP — {error[:60]}"
            if is_quota_error(error):
                msg = f"긴장 SKIP — 한도 ({error[:40]})"
            analysis.tension_summary = msg
            analysis.tension_notes = {}
            return
        text, err = extract_text(out)
        if err:
            analysis.tension_summary = f"긴장 SKIP — {err[:60]}"
            analysis.tension_notes = {}
            return
        data = json.loads(text or "[]")
    except Exception as exc:
        analysis.tension_summary = f"긴장 오류 — {exc}"[:80]
        analysis.tension_notes = {}
        print(f"{LOG} tension: {exc}", flush=True)
        return

    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        stance = str(row.get("stance") or "caution").lower()
        rationale = str(row.get("rationale") or "").strip()[:50]
        if not code:
            continue
        notes[code] = f"{stance} — {rationale}" if rationale else stance
    analysis.tension_notes = notes
    analysis.tension_summary = f"점수↔액션 긴장 advisory · {len(notes)}종목"
    if last_model_used():
        analysis.tension_summary += f" · {last_model_used()}"


def apply_winner_ladder(analysis, *, progress: Callable[[str], None] | None = None) -> None:
    """수익 종목 분할 익절 사다리 조언."""
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    mode = str(cfg.get("winner_ladder", "advisory") or "off").lower()
    if mode != "advisory":
        analysis.winner_ladder_lines = []
        return
    min_pct = float(cfg.get("winner_ladder_min_pct", 8))
    cands = []
    for r in analysis.rows:
        ret = float(r.position.return_pct)
        if ret < min_pct or r.action.kind not in _WINNER_ACTIONS:
            continue
        h = r.position.holding
        cands.append(
            {
                "code": h.code,
                "name": h.name or h.code,
                "return_pct": round(ret, 2),
                "weight": round(float(r.weight_pct), 2),
                "price": round(float(r.position.price)),
                "avg": round(float(h.avg_price)),
                "qty": int(h.qty),
                "score": _score_of(r),
                "action": r.action.kind,
            }
        )
    if not cands:
        analysis.winner_ladder_lines = []
        return
    if progress:
        progress(f"[watch real] AI 익절 사다리 ({len(cands)}종목 · ≥{min_pct:g}%)")
    prompt = (
        f"당신은 트레이더입니다. 수익률 ≥{min_pct:g}% 인 타사 계좌 보유 종목에 "
        "HTS 수동 분할 익절 사다리(가격·수량 비율)를 제안하세요.\n"
        "ladder 한 줄(예: '+12% 1/3 · +18% 1/3 · 잔량 트레일'). 물타기·신규매수 금지. JSON 배열만.\n\n"
        f"[승자]\n{json.dumps(cands, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _LADDER_SCHEMA,
        },
    }
    lines: list[str] = []
    try:
        out, error = post_gemini(body, log_tag="watch-real-ladder")
        if error:
            analysis.winner_ladder_lines = [f"익절사다리 SKIP — {error[:60]}"]
            return
        text, err = extract_text(out)
        if err:
            analysis.winner_ladder_lines = [f"익절사다리 SKIP — {err[:60]}"]
            return
        data = json.loads(text or "[]")
    except Exception as exc:
        analysis.winner_ladder_lines = [f"익절사다리 오류 — {exc}"[:80]]
        print(f"{LOG} ladder: {exc}", flush=True)
        return

    name_by = {r.position.holding.code: (r.position.holding.name or r.position.holding.code) for r in analysis.rows}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        ladder = str(row.get("ladder") or "").strip()[:80]
        rationale = str(row.get("rationale") or "").strip()[:40]
        if not code or not ladder:
            continue
        name = name_by.get(code, code)
        line = f"{name}({code}): {ladder}"
        if rationale:
            line += f" — {rationale}"
        lines.append(line[:120])
    if last_model_used() and lines:
        lines.append(f"model {last_model_used()}")
    analysis.winner_ladder_lines = lines[:8]


def enrich_watch_real_anal(analysis, *, progress: Callable[[str], None] | None = None) -> None:
    """diagnose_account 직후 WR2·WR3. 손실 최소화 보조 라인은 진단 결과와 병행 표시."""
    try:
        apply_action_tension(analysis, progress=progress)
    except Exception as exc:
        analysis.tension_summary = f"긴장 오류 — {exc}"[:80]
        print(f"{LOG} tension: {exc}", flush=True)
    try:
        apply_winner_ladder(analysis, progress=progress)
    except Exception as exc:
        analysis.winner_ladder_lines = [f"익절사다리 오류 — {exc}"[:80]]
        print(f"{LOG} ladder: {exc}", flush=True)
    try:
        diagnosis = getattr(analysis, "diagnosis", None)
        existing = list(getattr(diagnosis, "loss_min_lines", None) or [])
        if existing:
            analysis.loss_min_lines = existing
        else:
            from trading.loss_min_planner import build_loss_min_bundle, format_playbook_fallback

            bundle = build_loss_min_bundle(analysis, rules=getattr(analysis, "rules", None))
            analysis.loss_min_lines = format_playbook_fallback(bundle, limit=6)
    except Exception as exc:
        analysis.loss_min_lines = []
        print(f"{LOG} loss_min: {exc}", flush=True)
