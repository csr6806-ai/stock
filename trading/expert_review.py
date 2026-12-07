"""매수·매도 승인 직전 AI 전문가 그룹 교차 검토 — Gemini 1회 호출로 종목별 최종 의견.

패널 (한 호출 안에서 역할별로 독립 판단 → CIO 가 종합):
  QUANT  퀀트 애널리스트 : 점수·지표가 매매 방향과 일관적인지, 근거의 신뢰도
  RISK   리스크 매니저   : 손실 한도·비중·시황·이벤트 위험, 손절가 적정성
  TRADER 단기 트레이더   : 타점·수급·모멘텀·체결 여건 (지금 실행할 타이밍인지)
  CIO    최고투자책임자  : 세 의견을 종합해 APPROVE(실행 권고) / CAUTION(조건부) / REJECT(보류 권고)
위원별로 따로 호출하지 않는다 — 승인 1건에 한도를 4배 쓰게 되어 LLM 한도 관리와 충돌.
결과는 승인 메시지에 종목별로 표시만 한다 (주문 여부는 사용자가 y·번호·n 으로 결정).
SKIP: Gemini 한도 초과(utils.gemini 쿨다운)·오류·시간 초과·설정 off 면 검토 없이 승인 메시지를 그대로 보낸다.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime

from utils.gemini import extract_text, is_quota_error, last_model_used, post_gemini_async

SIDE_BUY = "BUY"
SIDE_SELL = "SELL"
MAX_ITEMS = 10
REQUEST_TIMEOUT_SEC = 40.0
_TEXT_MAX = 60
ROLES = {"QUANT": "퀀트", "RISK": "리스크", "TRADER": "트레이더"}
VERDICTS = {"APPROVE": "실행 권고", "CAUTION": "조건부", "REJECT": "보류 권고"}
STANCES = {"AGREE": "동의", "NEUTRAL": "중립", "DISAGREE": "반대"}

_OPINION_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "role": {"type": "STRING", "enum": list(ROLES)},
        "stance": {"type": "STRING", "enum": list(STANCES)},
        "comment": {"type": "STRING"},
    },
    "required": ["role", "stance", "comment"],
    "propertyOrdering": ["role", "comment", "stance"],
}
_FIELDS = ("key", "opinions", "summary", "verdict", "confidence")
_RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "key": {"type": "STRING"},
            "opinions": {"type": "ARRAY", "items": _OPINION_SCHEMA},
            "summary": {"type": "STRING"},
            "verdict": {"type": "STRING", "enum": list(VERDICTS)},
            "confidence": {"type": "INTEGER"},
        },
        "required": list(_FIELDS),
        "propertyOrdering": list(_FIELDS),  # 위원 의견 → 종합 → 판정 순으로 쓰게
    },
}

_PROMPT_HEAD = """당신은 한국 주식 운용사의 투자위원회입니다. 자동매매 시스템이 아래 주문을 사용자 최종 승인 대기에 올렸습니다.
세 위원이 각자 독립적으로 의견을 내고, 위원장(CIO)이 종합해 verdict 를 정합니다.

[위원]
- QUANT (퀀트 애널리스트): 시스템 점수·지표가 매매 방향과 일관적인지, 근거가 과신·중복 계산은 아닌지.
- RISK (리스크 매니저): 손실 확대·비중·시황·이벤트(실적·재료 소멸) 위험, 손절가·수량의 적정성.
- TRADER (단기 트레이더): 지금이 실행 타이밍인지 — 타점·수급·모멘텀·추격 여부·체결 여건.

[판정 원칙]
- 시스템 근거를 그대로 믿지 말고 모순·누락된 위험을 지적하세요. 근거 숫자를 인용하세요.
- 매도(SELL): 손실 확대 방지·이익 보존 관점에서 지금 파는 것이 합리적인지. 반등 여지가 크면 반대.
- 매수(BUY): 손익비·추격 여부·시황·분할 매수 관점에서 지금 사는 것이 합리적인지.
- 매수 REJECT는 심각한 경우만: 상한가·목표 도달, 실현 불가, Panic, 치명 악재, 매수하한 미달 수급 붕괴.
  거래량 부족·RSI 과열·VWAP 이격·손익비 1:2 미달·섹터 집중은 CAUTION(축소)로 두고 REJECT 하지 마세요.
- verdict: APPROVE 실행 권고 / CAUTION 수량 축소·분할·조건부 / REJECT 보류 권고. confidence 0~100.
- comment·summary 는 한국어 40자 이내. 위원 3명(QUANT·RISK·TRADER) 의견을 모두 쓰세요.
- 입력된 모든 주문을 key 그대로 빠짐없이 JSON 배열로 반환하세요.

"""


@dataclass
class ReviewItem:
    key: str  # 승인 목록 항목 식별자 (종목코드 등)
    label: str
    side: str  # BUY / SELL
    order: str  # 주문 한 줄 (수량·가격·사유)
    evidence: list[str] = field(default_factory=list)  # 시스템 판단 근거 (점수·신호)


@dataclass
class AgentOpinion:
    role: str
    stance: str
    comment: str


@dataclass
class ExpertVerdict:
    key: str
    verdict: str
    confidence: int
    summary: str
    opinions: list[AgentOpinion] = field(default_factory=list)

    @property
    def head(self) -> str:
        return f"{VERDICTS.get(self.verdict, self.verdict)} ({self.verdict} · 확신 {self.confidence}%)"


@dataclass
class ReviewResult:
    verdicts: dict[str, ExpertVerdict] = field(default_factory=dict)
    skipped: str = ""  # SKIP 사유 (있으면 검토 없음)
    model: str = ""

    @property
    def quota_skipped(self) -> bool:
        return is_quota_error(self.skipped)

    def lines_for(self, key: str, indent: str = "   ") -> list[str]:
        """승인 목록 항목 아래에 붙일 줄 (일반 텍스트)."""
        v = self.verdicts.get(key)
        if v is None:
            return [] if self.skipped else [f"{indent}> AI 전문가 그룹: 응답에 종목 없음 — SKIP"]
        lines = [f"{indent}> AI 전문가 그룹: {v.head} — {v.summary}"]
        lines += [
            f"{indent}  - {ROLES.get(o.role, o.role)} {STANCES.get(o.stance, o.stance)}: {o.comment}"
            for o in v.opinions
        ]
        return lines

    def footer(self) -> str:
        if self.skipped:
            return f"* AI 전문가 그룹 검토: SKIP — {self.skipped}"
        return f"* AI 전문가 그룹 검토: 퀀트·리스크·트레이더 → CIO 종합 ({self.model or 'Gemini'}) · 참고용, 최종 결정은 직접"


def _item_block(idx: int, item: ReviewItem) -> str:
    lines = [f"#{idx} key={item.key} {item.side} {item.label} — {item.order}"]
    lines += [f"  - {e}" for e in item.evidence[:12]]
    return "\n".join(lines)


def build_prompt(items: list[ReviewItem], context: str = "", now: datetime | None = None) -> str:
    now = now or datetime.now()
    head = f"[현재 시각] {now:%Y-%m-%d %H:%M}\n"
    if context:
        head += f"[시장·계좌 상황] {context}\n"
    return head + _PROMPT_HEAD + "[주문 목록]\n" + "\n\n".join(_item_block(i, it) for i, it in enumerate(items, 1))


def parse_response(text: str, keys: set[str]) -> dict[str, ExpertVerdict]:
    """AI JSON → {key: ExpertVerdict}. 모르는 key·형식 오류 행은 버린다."""
    rows = json.loads(text or "[]")
    out: dict[str, ExpertVerdict] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        key = str(row.get("key", "")).strip()
        verdict = str(row.get("verdict", "")).strip().upper()
        if key not in keys or verdict not in VERDICTS:
            continue
        try:
            confidence = max(0, min(100, int(row.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0
        opinions = []
        for op in row.get("opinions") or []:
            if not isinstance(op, dict):
                continue
            role, stance = str(op.get("role", "")).upper(), str(op.get("stance", "")).upper()
            if role in ROLES and stance in STANCES:
                opinions.append(AgentOpinion(role, stance, str(op.get("comment", "")).strip()[:_TEXT_MAX]))
        order = list(ROLES)
        opinions.sort(key=lambda o: order.index(o.role))
        out[key] = ExpertVerdict(key, verdict, confidence, str(row.get("summary", "")).strip()[:_TEXT_MAX], opinions)
    return out


async def _review_async(items: list[ReviewItem], context: str) -> ReviewResult:
    body = {
        "contents": [{"parts": [{"text": build_prompt(items, context)}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _RESPONSE_SCHEMA,
        },
    }
    payload, error = await post_gemini_async(body, log_tag="expert-review", timeout=REQUEST_TIMEOUT_SEC, rounds=1)
    if error:
        return ReviewResult(skipped=error if is_quota_error(error) else f"AI 검토 실패 ({error[:60]})")
    assert payload is not None
    text, error = extract_text(payload)
    if error:
        return ReviewResult(skipped=f"AI 응답 오류 ({error[:60]})")
    try:
        verdicts = parse_response(text or "", {it.key for it in items})
    except json.JSONDecodeError as exc:
        return ReviewResult(skipped=f"AI 응답 JSON 파싱 실패 ({exc})")
    return ReviewResult(verdicts, model=last_model_used() or "")


def _run_sync(coro):
    """동기 호출부(명령 워커 스레드)용 — 이미 이벤트 루프가 돌고 있으면 별도 스레드에서 실행."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def review_orders(items: list[ReviewItem], *, context: str = "") -> ReviewResult:
    """승인 대기 주문 목록 검토. 예외를 밖으로 던지지 않는다 (실패·한도 초과는 skipped)."""
    from utils.settings import get_expert_review

    if not items:
        return ReviewResult(skipped="검토할 주문 없음")
    cfg = get_expert_review()
    if not cfg.get("enabled", True):
        return ReviewResult(skipped="설정 off (expert_review.enabled)")
    items = items[:MAX_ITEMS]
    timeout = float(cfg.get("timeout_sec", 60))
    try:
        result = _run_sync(asyncio.wait_for(_review_async(items, context), timeout))
    except asyncio.TimeoutError:
        result = ReviewResult(skipped=f"AI 응답 시간 초과({timeout:g}초)")
    except Exception as exc:
        result = ReviewResult(skipped=f"AI 검토 오류 ({exc})"[:120])
    print(
        f"[expert-review] {len(items)}건 · "
        + (f"SKIP {result.skipped}" if result.skipped else f"판정 {len(result.verdicts)}건"),
        flush=True,
    )
    return result
