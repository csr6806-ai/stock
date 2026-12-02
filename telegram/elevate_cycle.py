"""15분 고도화 사이클 — 제안 생성 (시스템 기능 · 매매 수익 관점 교대)."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import datetime

from utils.elevate_state import LANES, set_pending
from utils.gemini import extract_text, is_quota_error, last_model_used, post_gemini_async

LOG = "[elevate-cycle]"

_LANE_LABEL = {"system": "시스템 기능", "trading": "매매·수익"}

_SYSTEM_PROMPT = """당신은 ai-stock(키움 REST 자동매매 + 텔레그램 봇, Python) CTO입니다.
이번 슬롯은 **시스템 기능** 고도화입니다 — 버그·공통화·개발 효율·설정값 분리·테스트 보강 등.
사용자 JSON의 implemented·code_facts·recent_code_changes·pending_code_changes를 근거로
한 세션(15분) 안에 끝낼 수 있는 과제 1건을 제안하세요. 매매 전략 파라미터 튜닝은 제외.
한국어, 이모지 없음. JSON 객체 하나만 출력."""

_TRADING_PROMPT = """당신은 ai-stock 프로젝트의 수석 퀀트 트레이더입니다.
이번 슬롯은 **매매·수익률** 고도화입니다 — 복기·진입/청산·주포 수급·리스크·auto buy/sell 엣지 등.
사용자 JSON의 stats.trades·signals·implemented를 근거로 수치를 인용하고, DB/프레임워크 전환은 제외.
한 세션 안에 코드로 반영 가능한 과제 1건. 한국어, 이모지 없음. JSON 객체 하나만 출력."""

_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "summary": {"type": "STRING"},
        "design_outline": {"type": "STRING"},
    },
    "required": ["title", "summary", "design_outline"],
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


async def _ask_lane(lane: str, context: dict, *, timeout: float) -> ProposalResult:
    prompt = _SYSTEM_PROMPT if lane == "system" else _TRADING_PROMPT
    config: dict = {
        "responseMimeType": "application/json",
        "responseSchema": _SCHEMA,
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
    missing = [k for k in _SCHEMA["required"] if not str(data.get(k) or "").strip()]
    if missing:
        return ProposalResult(skipped=f"필드 누락 {missing}")
    return ProposalResult(
        lane=lane,
        title=str(data["title"]).strip(),
        summary=str(data["summary"]).strip(),
        outline=str(data["design_outline"]).strip(),
        model=last_model_used() or "",
    )


def generate_proposal(lane: str, cfg: dict) -> ProposalResult:
    from telegram.daily_reviewer import ARCHITECTURE, IMPLEMENTED, collect_context

    review_days = int(cfg.get("review_days", 30))
    try:
        context, evidence = collect_context(
            review_days,
            int(cfg.get("history_days", 14)),
            changelog_days=int(cfg.get("changelog_days", 30)),
            changelog_max=int(cfg.get("changelog_max_entries", 15)),
        )
    except Exception as exc:
        return ProposalResult(skipped=f"현황 수집 실패 ({exc})")
    context["implemented"] = IMPLEMENTED
    context["architecture"] = ARCHITECTURE
    timeout = float(cfg.get("timeout_sec", 90))
    started = time.monotonic()
    try:
        res = asyncio.run(asyncio.wait_for(_ask_lane(lane, context, timeout=timeout), timeout + 30))
    except asyncio.TimeoutError:
        return ProposalResult(skipped=f"AI 시간 초과 ({timeout:g}초)")
    except Exception as exc:
        return ProposalResult(skipped=f"AI 오류 ({exc})"[:120])
    res.evidence = evidence
    print(
        f"{LOG} lane={lane} "
        + (f"SKIP {res.skipped}" if res.skipped else f"ok title={res.title[:40]!r}")
        + f" · {time.monotonic() - started:.1f}s",
        flush=True,
    )
    return res


def format_proposal_telegram(res: ProposalResult, now: datetime | None = None) -> str:
    from trading.report_format import SEP

    now = now or datetime.now()
    label = _LANE_LABEL.get(res.lane, res.lane)
    if res.skipped:
        return "\n".join(
            [
                "[고도화 제안]",
                f"* SKIP — {res.skipped}",
                f"> {now:%m/%d %H:%M} · 다음 15분 슬롯에 다시 제안합니다.",
            ]
        )
    return "\n".join(
        [
            f"[고도화 제안 · {label}] {now:%m/%d %H:%M}",
            f"* 주제: {res.title}",
            f"* 요약: {res.summary}",
            SEP,
            "> y / yes / 승인 — 설계·개발 시작 (백그라운드 3~15분)",
            "> n / no / 취소 — 이번 슬롯 건너뜀 (다음 15분에 다른 제안)",
        ]
    )


def run_propose_for_slot(lane: str, slot: str, cfg: dict) -> ProposalResult:
    from telegram.tel_send import send_message

    res = generate_proposal(lane, cfg)
    send_message(format_proposal_telegram(res))
    if res.skipped:
        return res
    set_pending(
        lane=lane,
        slot=slot,
        title=res.title,
        summary=res.summary,
        outline=res.outline,
        evidence=res.evidence,
    )
    return res