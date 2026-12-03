"""고도화 사이클 — 제안 생성 (매매·수익 + 주식 전문가 검토, 이력 기반 중복 방지)."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import datetime

from utils.elevate_history import (
    collect_avoid_history,
    evidence_suffix,
    find_duplicate,
    record_proposal,
)
from utils.elevate_state import set_pending
from utils.gemini import extract_text, is_quota_error, last_model_used, post_gemini_async

LOG = "[elevate-cycle]"

_LANE_LABEL = {"system": "시스템 기능", "trading": "매매·수익"}

_DEDUP_RULES = """
중복 금지 (매우 중요):
- avoid_history.avoid_titles · daily_briefing_topics · elevate_proposals · elevate_implementations · recent_code_changes
  에 이미 있는 주제·동일 파일 통합·동일 기능은 다시 제안하지 않는다.
- 이미 반영된 changelog 제목(#번호)과 같은 작업을 반복하지 않는다.
- 같은 문제면 **다음 단계·다른 각도·검증·확장**만 제안하고, title 에 '(후속)' 등을 붙인다.
- 순수 반복·이미 끝난 공통화/helpers 통합을 다시 제안하지 않는다.
"""

_SYSTEM_PROMPT = f"""당신은 ai-stock(키움 REST 자동매매 + 텔레그램 봇, Python) CTO입니다.
이번 슬롯은 **시스템 기능** 고도화입니다 — 버그·공통화·개발 효율·설정값 분리·테스트 보강 등.
사용자 JSON의 implemented·code_facts·recent_code_changes·pending_code_changes·avoid_history 를 근거로
한 세션 안에 끝낼 수 있는 **아직 안 한** 과제 1건을 제안하세요. 매매 전략 파라미터 튜닝은 제외.
{_DEDUP_RULES}
한국어, 이모지 없음. JSON 객체 하나만 출력."""

_TRADING_PROMPT = f"""당신은 ai-stock 프로젝트 수석 매매 전략 총괄입니다.
이번 슬롯은 **매매·수익률** 고도화만 다룹니다. 순수 시스템 공통화·리팩터링(수익과 무관)은 제외합니다.

절차 (반드시 순서대로 JSON에 담기):
1) stats.trades·stats.signals·implemented·recent_code_changes·avoid_history 를 읽는다.
2) 3인 전문가 검토를 각 150자 이내로 (없는 수치는 만들지 않음).
   - expert_stock / expert_trader / expert_risk
3) profit_angle 한 줄.
4) **아직 개발·제안되지 않은** 고도화 1건 — title·summary·design_outline.
{_DEDUP_RULES}
한국어, 이모지 없음. JSON 객체 하나만 출력."""

_SCHEMA_SYSTEM = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "summary": {"type": "STRING"},
        "design_outline": {"type": "STRING"},
    },
    "required": ["title", "summary", "design_outline"],
}

_SCHEMA_TRADING = {
    "type": "OBJECT",
    "properties": {
        "expert_stock": {"type": "STRING"},
        "expert_trader": {"type": "STRING"},
        "expert_risk": {"type": "STRING"},
        "profit_angle": {"type": "STRING"},
        "title": {"type": "STRING"},
        "summary": {"type": "STRING"},
        "design_outline": {"type": "STRING"},
    },
    "required": [
        "expert_stock",
        "expert_trader",
        "expert_risk",
        "profit_angle",
        "title",
        "summary",
        "design_outline",
    ],
}


@dataclass
class ProposalResult:
    skipped: str = ""
    lane: str = ""
    title: str = ""
    summary: str = ""
    outline: str = ""
    evidence: str = ""
    model: str = ""
    expert: dict = field(default_factory=dict)
    dedupe_hit: dict | None = None


async def _ask_lane(lane: str, context: dict, *, timeout: float) -> ProposalResult:
    prompt = _SYSTEM_PROMPT if lane == "system" else _TRADING_PROMPT
    schema = _SCHEMA_SYSTEM if lane == "system" else _SCHEMA_TRADING
    config: dict = {
        "responseMimeType": "application/json",
        "responseSchema": schema,
        "temperature": 0.35,
    }
    body = {
        "systemInstruction": {"parts": [{"text": prompt}]},
        "contents": [{"parts": [{"text": json.dumps({**context, "lane": lane}, ensure_ascii=False)}]}],
        "generationConfig": config,
    }
    payload, error = await post_gemini_async(body, log_tag=f"elevate-{lane}", timeout=timeout, rounds=1)
    if error:
        return ProposalResult(skipped=error if is_quota_error(error) else f"AI 호출 실패 ({error[:80]})")
    text, error = extract_text(payload or {})
    if error:
        return ProposalResult(skipped=f"AI 응답 오류 ({error[:80]})")
    try:
        data = json.loads(text or "{}")
    except json.JSONDecodeError as exc:
        return ProposalResult(skipped=f"JSON 파싱 실패 ({exc})")
    missing = [k for k in schema["required"] if not str(data.get(k) or "").strip()]
    if missing:
        return ProposalResult(skipped=f"필드 누락 {missing}")
    expert = {}
    if lane == "trading":
        expert = {
            "stock": str(data["expert_stock"]).strip(),
            "trader": str(data["expert_trader"]).strip(),
            "risk": str(data["expert_risk"]).strip(),
            "profit_angle": str(data["profit_angle"]).strip(),
        }
    return ProposalResult(
        lane=lane,
        title=str(data["title"]).strip(),
        summary=str(data["summary"]).strip(),
        outline=str(data["design_outline"]).strip(),
        expert=expert,
        model=last_model_used() or "",
    )


def _build_context(cfg: dict) -> tuple[dict, str, dict]:
    from telegram.daily_reviewer import ARCHITECTURE, IMPLEMENTED, collect_context

    review_days = int(cfg.get("review_days", 30))
    history_days = int(cfg.get("history_days", 14))
    changelog_days = int(cfg.get("changelog_days", 30))
    changelog_max = int(cfg.get("changelog_max_entries", 15))
    context, evidence = collect_context(
        review_days,
        history_days,
        changelog_days=changelog_days,
        changelog_max=changelog_max,
    )
    avoid = collect_avoid_history(
        history_days=max(history_days, 30),
        changelog_days=changelog_days,
        changelog_max=max(changelog_max, 25),
    )
    context["implemented"] = IMPLEMENTED
    context["architecture"] = ARCHITECTURE
    context["avoid_history"] = avoid
    context["elevate_focus"] = (
        "매매·수익률 우선 — 시스템 공통화는 수익 개선과 직결될 때만"
        if str(cfg.get("lane_mode", "trading")) == "trading"
        else cfg.get("lane_mode")
    )
    if "고도화제안" not in evidence:
        evidence = evidence + evidence_suffix(avoid)
    return context, evidence, avoid


def generate_proposal(lane: str, cfg: dict) -> ProposalResult:
    try:
        context, evidence, avoid = _build_context(cfg)
    except Exception as exc:
        return ProposalResult(skipped=f"현황 수집 실패 ({exc})")
    timeout = float(cfg.get("timeout_sec", 90))
    started = time.monotonic()
    try:
        res = asyncio.run(asyncio.wait_for(_ask_lane(lane, context, timeout=timeout), timeout + 30))
    except asyncio.TimeoutError:
        return ProposalResult(skipped=f"AI 시간 초과 ({timeout:g}초)")
    except Exception as exc:
        return ProposalResult(skipped=f"AI 오류 ({exc})"[:120])

    if not res.skipped:
        hit = find_duplicate(res.title, res.summary, history=avoid)
        if hit:
            print(
                f"{LOG} duplicate hit sim={hit.get('similarity')} ← {hit.get('source')} {hit.get('title', '')[:40]}",
                flush=True,
            )
            # 1회 재시도: 충돌 제목을 명시적으로 금지
            context = {
                **context,
                "forced_avoid": [
                    hit.get("title"),
                    res.title,
                    *(context.get("avoid_history") or {}).get("avoid_titles", [])[:25],
                ],
                "retry_note": f"직전 제안 '{res.title}' 은 기존 '{hit.get('title')}' 와 중복. 완전히 다른 과제를 제안하라.",
            }
            try:
                res2 = asyncio.run(asyncio.wait_for(_ask_lane(lane, context, timeout=timeout), timeout + 30))
            except Exception as exc:
                res2 = ProposalResult(skipped=f"중복 재시도 실패 ({exc})"[:100])
            if res2.skipped:
                res = ProposalResult(
                    skipped=f"중복 제안으로 보류 (유사: {hit.get('title', '')[:40]})",
                    dedupe_hit=hit,
                )
            else:
                hit2 = find_duplicate(res2.title, res2.summary, history=avoid)
                if hit2:
                    res = ProposalResult(
                        skipped=f"중복 제안으로 보류 (유사: {hit2.get('title', '')[:40]})",
                        dedupe_hit=hit2,
                    )
                else:
                    res = res2
                    res.dedupe_hit = hit  # 참고: 1차가 중복이었음

    res.evidence = evidence
    print(
        f"{LOG} lane={lane} "
        + (f"SKIP {res.skipped}" if res.skipped else f"ok title={res.title[:40]!r}")
        + f" · {time.monotonic() - started:.1f}s"
        + f" · avoid={avoid.get('counts', {})}",
        flush=True,
    )
    return res


def format_proposal_telegram(res: ProposalResult, now: datetime | None = None, *, interval_min: int = 10) -> str:
    from trading.report_format import SEP

    now = now or datetime.now()
    iv = max(5, interval_min)
    label = _LANE_LABEL.get(res.lane, res.lane)
    if res.skipped:
        lines = [
            "[고도화 제안]",
            f"* SKIP — {res.skipped}",
            f"> {now:%m/%d %H:%M} · 다음 {iv}분 슬롯에 다시 제안합니다.",
        ]
        if res.evidence:
            lines.append(f"> {res.evidence}")
        return "\n".join(lines)
    lines = [
        f"[고도화 제안 · {label}] {now:%m/%d %H:%M}",
    ]
    if res.lane == "trading" and res.expert:
        lines += [
            "[전문가 검토]",
            f" - 주식·시장: {res.expert.get('stock', '')}",
            f" - 실전 매매: {res.expert.get('trader', '')}",
            f" - 리스크: {res.expert.get('risk', '')}",
            f"* 수익 엣지: {res.expert.get('profit_angle', '')}",
            SEP,
        ]
    lines += [
        f"* 주제: {res.title}",
        f"* 요약: {res.summary}",
        SEP,
        "> y / yes / 승인 — 설계·개발 시작 (백그라운드 3~15분)",
        f"> n / no / 취소 — 이번 슬롯 건너뜀 (다음 {iv}분에 다른 제안)",
    ]
    if res.evidence:
        lines.append(f"> {res.evidence}")
    return "\n".join(lines)


def run_propose_for_slot(lane: str, slot: str, cfg: dict) -> ProposalResult:
    from telegram.tel_send import send_message

    res = generate_proposal(lane, cfg)
    iv = int(cfg.get("interval_min", 10))
    send_message(format_proposal_telegram(res, interval_min=iv))
    if res.skipped:
        return res
    record_proposal(
        lane=lane,
        title=res.title,
        summary=res.summary,
        outline=res.outline,
        status="proposed",
        slot=slot,
        expert=res.expert,
    )
    set_pending(
        lane=lane,
        slot=slot,
        title=res.title,
        summary=res.summary,
        outline=res.outline,
        evidence=res.evidence,
        expert=res.expert,
        lane_mode=str(cfg.get("lane_mode", "trading")),
    )
    return res


def resolve_lane(cfg: dict, state: dict) -> str:
    mode = str(cfg.get("lane_mode", "trading")).lower()
    if mode == "trading":
        return "trading"
    if mode == "system":
        return "system"
    lane = str(state.get("next_lane") or "trading")
    return lane if lane in ("system", "trading") else "trading"
