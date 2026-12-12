"""타사 계좌 AI 연동 2종 — 같은 Gemini 호출 경로, 역할·입력만 다르다.

  계좌 정보 (watch real {계좌})      : AI 계좌 종합 점검 — PB·리스크 전문가가 (1) 종목·섹터 쏠림 (2) 손실 규모 대비 리스크 관리
                                       (3) 기계적 대응 조언을 최대 4줄로 진단. 입력 = 계좌 요약 + 종목별 비중·수익률·손익·업종
                                       + 기준(loss_deadline_pct · concentration_pct). diagnose_portfolio()
  계좌 분석 (watch real anal {계좌}) : AI 매매 실행 지시 — 기계적 리스크 관리자가 종목별 추천 대응 액션(position_action) 기준
                                       오늘 실행할 HTS/MTS 주문 3줄, 물타기·신규 매수 금지. diagnose_account()
  utils.gemini.post_gemini_async 재사용 — Google Gemini generateContent REST(httpx 비동기), 후보 모델 순서대로 fallback,
  한도 초과(429) 시 쿨다운 동안 SKIP. 추론 강도(thinkingLevel)는 기본 low — 액션은 규칙으로 이미 정해져 있어 깊은 추론이 필요 없고 응답이 빨라진다.
  시간 제한은 모델당(timeout_sec)과 전체(total_timeout_sec)를 따로 둬 첫 모델이 느려도 다음 모델로 넘어갈 수 있게 한다.
  실패·시간 초과·한도 초과는 예외 대신 AdvisorResult.skipped 로 돌려 리포트 본문은 항상 나가게 한다.
  설정: settings portfolio_advisor (timeout_sec · total_timeout_sec · thinking_level · enabled · loss_deadline_pct · concentration_pct).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field

from utils.gemini import (
    GEMINI_MODEL_CANDIDATES,
    extract_text,
    is_quota_error,
    last_model_used,
    post_gemini_async,
)
from utils.google_ai_keys import configured_google_ai_api_keys

LOG = "[portfolio-advisor]"

MAX_BULLETS = 3  # 매매 실행 지시
DIAGNOSIS_BULLETS = 4  # 계좌 종합 점검
_BULLET_MAX_CHARS = 160
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")


def propose_swap_candidates(
    holdings,
    buy_candidates: list[dict],
    *,
    sell_scores: dict[str, int] | None = None,
    held_scores: dict[str, int] | None = None,
    host: str | None = None,
):
    """교체 매매 후보 — trading.swap_rebalance.propose_rebalance_swaps 래퍼.

    holdings: Portfolio 또는 HeldRow 목록
    buy_candidates: [{code, name, buy_score|score|total}, ...]
    """
    from trading.swap_rebalance import BuyRow, HeldRow, holdings_from_portfolio, propose_rebalance_swaps

    if holdings and hasattr(holdings, "positions"):
        held_rows = holdings_from_portfolio(
            holdings, host=host, sell_scores=sell_scores, held_scores=held_scores
        )
    else:
        held_rows = list(holdings or [])
        if sell_scores or held_scores:
            for h in held_rows:
                if isinstance(h, HeldRow):
                    if sell_scores and h.code in sell_scores:
                        h.sell_score = int(sell_scores[h.code])
                    if held_scores and h.code in held_scores:
                        h.held_score = int(held_scores[h.code])
    buys = []
    for b in buy_candidates or []:
        if isinstance(b, BuyRow):
            buys.append(b)
            continue
        code = str(b.get("code") or "")
        if not code:
            continue
        score = int(b.get("buy_score", b.get("score", b.get("total", 0))) or 0)
        sector = str(b.get("sector") or "").strip()
        if not sector:
            try:
                from trading.portfolio_manager import stock_sector

                sector = str(stock_sector(code) or "").strip()
            except Exception:
                sector = ""
        buys.append(
            BuyRow(code=code, name=str(b.get("name") or code), buy_score=score, sector=sector)
        )
    return propose_rebalance_swaps(held_rows, buys)

DIAGNOSIS_PROMPT = """당신은 20년 경력의 개인 자산관리(PB)·리스크 관리 전문가입니다.
사용자가 수동으로 운용하는 타사 증권 계좌의 실시간 잔고 데이터(JSON)를 보고, 아래 세 가지를 간결하게 진단하세요.

1. 쏠림 현상: 특정 종목 또는 섹터(같은 업종·테마로 묶이는 종목들)의 비중이 과다한지. 비중 수치와 종목명을 근거로 든다.
   rules.concentration_pct 이상인 단일 종목, 같은 섹터 합계가 50% 이상이면 쏠림으로 본다.
   depth_risk.sector_weights · cross_account_risk(복수 증권사 합산 중복·섹터)가 있으면 반드시 반영한다.
2. 손실 규모에 따른 리스크 관리 상태: 총 수익률을 rules.loss_deadline_pct(손실 데드라인)와 비교하고,
   손실 금액이 큰 종목(손익 원화 기준)이 계좌 전체에 주는 영향을 짚는다.
   depth_risk.peak_drawdowns(고점 반납) · morning_deltas(당일 급변) · prior_actions(직전 분석 액션·soft-exit 무시)가 있으면 우선 근거로 쓴다.
3. 기계적 대응 조언: 감정이 아닌 규칙 기반 행동 지침. 손절선(-8%)을 이미 크게 넘긴 심층 손실 종목에는 무조건 투매·물타기를 권하지 말고
   (1) 수급·차트가 무너진 종목의 기회비용 정리 (2) 반등 여력 종목은 저항선·MA20 반등 시 분할 탈출·최종 방어선 설정
   (3) 소액 손실 종목 정리로 선택과 집중, 과다 비중 축소, 신규 매수 중단 등.
   stagnant(정체 보유) 종목이 있으면 기회비용 정리를 대응 조언에 포함한다.

규칙:
- 주어진 데이터만 근거로 한다. 뉴스·실적·목표주가 등 데이터에 없는 사실을 지어내지 않는다.
- depth_risk·cross_account_risk 필드는 이미 계산된 사실이다. 수치를 재계산·과장하지 말고 그대로 인용한다.
- 특정 신규 종목 매수 추천, 수익 보장 표현을 하지 않는다.
- 한국어, 이모지·특수 기호 없이 쓴다. 숫자는 데이터의 값을 그대로 쓰되 비중·수익률은 소수 첫째 자리까지.
- bullets 는 최대 4개, 각 항목 120자 이내. 각 항목은 '편중 리스크:', '손익 현황:', '대응 조언:' 처럼 짧은 제목으로 시작한다.
- 반드시 JSON {"bullets": ["...", "..."]} 형식으로만 답한다."""

ACTION_PROMPT = """당신은 기계적인 리스크 관리자입니다. 사용자의 감정을 배제하고, 제공된 종목별 '수익률'과
'추천 대응 액션(recommended_action: 전량 손절 / 손절 놓침·전량 정리 / 반등 시 탈출 / 심층 손실 관리 / 전량 익절 / 비중 축소 / 강력 보유 / 보유 관망)'과
loss_stage·rebound_target_price·final_floor_price·guide_summary 데이터를 바탕으로 오늘 장에서 실행할 HTS/MTS 매매를 딱 3줄로 지시하세요.
물타기(평단가 낮추기) 조언은 절대 금지합니다.

판단 원칙:
- recommended_action 이 이미 규칙(rules)으로 정해진 결론이다. 그 결론을 뒤집지 말고 실행 순서와 수량만 정한다.
- 긴급도: 전량 손절 > 손절 놓침·전량 정리 > 반등 시 탈출(지정가 예약) > 심층 손실 관리 > 전량 익절 > 비중 축소 > 보유.
- '반등 시 탈출'·'심층 손실 관리' 종목에는 당장 시장가 전량 매도를 지시하지 말고 '[반등탈출]' 태그로
  rebound_target_price 지정가 매도(보유 수량의 rules.partial_sell_ratio 또는 절반)와 final_floor_price 이탈 시 손절을 1줄에 명시한다.
- '손절 놓침·전량 정리'(-8% 손절 시기를 지난 뒤 점수 낮음)는 '[놓침청산]' 태그로 시장가 또는 지정가 전량 매도.
- 손절 골든타임(전량 손절)만 즉시 시장가 전량 매도.

출력 규칙:
- 각 줄은 '[매도]', '[놓침청산]', '[반등탈출]', '[익절]', '[비중축소]', '[보유유지]' 중 하나로 시작한다.
- 정확히 3줄, 줄당 120자 이내, 한국어, 이모지 없이. 신규 매수·추가 매수 지시 금지.
- 반드시 JSON {"bullets": ["...", "...", "..."]} 형식으로만 답한다."""

_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {"bullets": {"type": "ARRAY", "items": {"type": "STRING"}}},
    "required": ["bullets"],
}


@dataclass
class AdvisorResult:
    bullets: list[str] = field(default_factory=list)
    skipped: str = ""  # 진단 못 한 사유 (설정 off · 한도 초과 · 시간 초과 · 응답 오류)
    model: str = ""
    usage: dict = field(default_factory=dict)  # Gemini usageMetadata (입력·출력·추론 토큰)

    @property
    def quota_skipped(self) -> bool:
        return is_quota_error(self.skipped)

    def usage_text(self) -> str:
        u = self.usage or {}
        parts = [
            f"{label} {int(u[key]):,}"
            for key, label in (("promptTokenCount", "입력"), ("candidatesTokenCount", "출력"), ("thoughtsTokenCount", "추론"))
            if u.get(key) is not None
        ]
        return "토큰 " + " / ".join(parts) if parts else "토큰 정보 없음"


def portfolio_payload(pf, *, host: str | None = None, rules: dict | None = None) -> dict:
    """ExternalPortfolio → 계좌 종합 점검용 dict (계좌 요약 + 종목별 비중·수익률·손익·업종, 비중 높은 순)."""
    from utils.stock_lookup import lookup_stock_meta

    positions = []
    for p in pf.evaluated:
        h = p.holding
        try:
            sector = str(lookup_stock_meta(h.code, host=host).get("sector") or "")
        except Exception:
            sector = ""
        positions.append(
            {
                "name": h.name or h.code,
                "sector": sector,
                "weight_pct": round(pf.weight_pct(p), 2),
                "return_pct": round(p.return_pct, 2),
                "pnl_krw": round(p.pnl),
                "value_krw": round(p.value),
                "day_change_pct": p.change_pct,
            }
        )
    return {
        "account": pf.account,
        "broker": pf.broker,
        "as_of": f"{pf.run_at:%Y-%m-%d %H:%M}",
        "summary": {
            "total_cost_krw": round(pf.total_cost),
            "total_value_krw": round(pf.total_value),
            "total_pnl_krw": round(pf.total_pnl),
            "total_return_pct": round(pf.total_return_pct, 2),
            "positions": len(pf.evaluated),
            "price_failed": [p.holding.name or p.holding.code for p in pf.failed],
        },
        "positions": positions,
        "rules": rules or {"loss_deadline_pct": -15, "concentration_pct": 20},
    }


def analysis_payload(analysis) -> dict:
    """AccountAnalysis(position_action) → LLM 전달용 dict — 계좌 요약 · 종목별 수익률·비중·점수·recommended_action · 규칙."""
    from trading.position_action import ACTION_ORDER

    pf, rules = analysis.portfolio, analysis.rules
    labels = rules.labels()
    return {
        "account": pf.account,
        "broker": pf.broker,
        "as_of": f"{pf.run_at:%Y-%m-%d %H:%M}",
        "summary": {
            "total_cost_krw": round(pf.total_cost),
            "total_value_krw": round(pf.total_value),
            "total_pnl_krw": round(pf.total_pnl),
            "total_return_pct": round(pf.total_return_pct, 2),
            "positions": len(analysis.rows),
            "action_counts": {labels[k]: analysis.count(k) for k in ACTION_ORDER},
        },
        "positions": [r.to_dict() for r in analysis.rows],
        "rules": {
            "hard_stop_pct": rules.hard_stop_pct,
            "missed_stop_pct": rules.missed_stop_pct,
            "deep_loss_pct": rules.deep_loss_pct,
            "rebound_min_score": rules.rebound_min_score,
            "collapse_max_score": rules.collapse_max_score,
            "rebound_exit_ratio": rules.rebound_exit_ratio,
            "final_floor_buffer_pct": rules.final_floor_buffer_pct,
            "take_profit_pct": rules.take_profit_pct,
            "exit_score": rules.exit_score,
            "hold_score": rules.hold_score,
            "partial_sell_ratio": rules.partial_sell_ratio,
        },
    }


def clean_bullets(raw: list, limit: int = MAX_BULLETS) -> list[str]:
    """글머리 기호·이모지 제거, 빈 줄 버림, 최대 limit 개 · 항목당 길이 제한."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        text = _EMOJI.sub("", str(item)).strip().lstrip("-*•· ").strip()
        if text:
            out.append(text if len(text) <= _BULLET_MAX_CHARS else text[: _BULLET_MAX_CHARS - 3] + "...")
    return out[:limit]


async def get_ai_portfolio_diagnosis(
    portfolio_data: dict,
    *,
    timeout: float = 60.0,
    thinking_level: str = "low",
    system_prompt: str = ACTION_PROMPT,
    max_bullets: int = MAX_BULLETS,
) -> AdvisorResult:
    """계좌 dict → Gemini 응답 bullets. 기본은 매매 실행 지시(analysis_payload · 3줄),
    계좌 종합 점검은 DIAGNOSIS_PROMPT · portfolio_payload · 4줄. timeout 은 모델 1개당 응답 대기. 예외를 던지지 않는다."""
    config: dict = {
        "temperature": 0.3,
        "responseMimeType": "application/json",
        "responseSchema": _RESPONSE_SCHEMA,
    }
    if thinking_level:
        config["thinkingConfig"] = {"thinkingLevel": thinking_level}
    body = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"parts": [{"text": json.dumps(portfolio_data, ensure_ascii=False)}]}],
        "generationConfig": config,
    }
    payload, error = await post_gemini_async(body, log_tag="portfolio-advisor", timeout=timeout, rounds=1)
    if error:
        return AdvisorResult(skipped=error if is_quota_error(error) else f"AI 진단 실패 ({error[:60]})")
    assert payload is not None
    model, usage = last_model_used() or "", dict(payload.get("usageMetadata") or {})
    text, error = extract_text(payload)
    if error:
        return AdvisorResult(skipped=f"AI 응답 오류 ({error[:60]})", model=model, usage=usage)
    try:
        bullets = clean_bullets(json.loads(text or "{}").get("bullets"), max_bullets)
    except (json.JSONDecodeError, AttributeError) as exc:
        return AdvisorResult(skipped=f"AI 응답 JSON 파싱 실패 ({exc})"[:80], model=model, usage=usage)
    if not bullets:
        return AdvisorResult(skipped="AI 응답에 진단 내용이 없습니다", model=model, usage=usage)
    return AdvisorResult(bullets, model=model, usage=usage)


def _run(job: str, account: str, count: int, data: dict, *, prompt: str, role: str, max_bullets: int, cfg: dict) -> AdvisorResult:
    """동기 호출 공용 — 연동 방식·모델 순서·소요 시간·토큰을 터미널에 남긴다. 이벤트 루프가 없는 스레드에서 호출할 것."""
    per_model = float(cfg.get("timeout_sec", 60))
    total = max(float(cfg.get("total_timeout_sec", 150)), per_model)
    thinking = str(cfg.get("thinking_level") or "")
    keys = len(configured_google_ai_api_keys())
    print(f"{LOG} {job} 시작 — {account} {count}종목 · 입력 JSON {len(json.dumps(data, ensure_ascii=False)):,}자", flush=True)
    print(
        f"{LOG} 연동: Google Gemini generateContent REST (httpx 비동기 · utils/gemini.post_gemini_async)"
        f" · systemInstruction({role}) + JSON 응답 스키마 {{bullets}}"
        f" · 추론 {thinking or '기본'} · temperature 0.3 · API 키 {keys}개 무작위",
        flush=True,
    )
    print(
        f"{LOG} 모델 순서: {' → '.join(GEMINI_MODEL_CANDIDATES)} · 모델당 {per_model:g}초 · 전체 {total:g}초"
        " (실패·시간 초과 시 다음 모델)",
        flush=True,
    )
    started = time.monotonic()
    coro = get_ai_portfolio_diagnosis(
        data, timeout=per_model, thinking_level=thinking, system_prompt=prompt, max_bullets=max_bullets
    )
    try:
        result = asyncio.run(asyncio.wait_for(coro, total))
    except asyncio.TimeoutError:
        result = AdvisorResult(skipped=f"AI 응답 시간 초과(전체 {total:g}초)")
    except Exception as exc:
        result = AdvisorResult(skipped=f"AI 진단 오류 ({exc})"[:120])
    elapsed = time.monotonic() - started
    if result.skipped:
        print(f"{LOG} {account} {job} · SKIP {result.skipped} · 총 {elapsed:.1f}초", flush=True)
    else:
        print(
            f"{LOG} {account} {job} · 완료 {len(result.bullets)}줄 · 모델 {result.model} · 총 {elapsed:.1f}초 · {result.usage_text()}",
            flush=True,
        )
    return result


def diagnose_portfolio(pf, *, host: str | None = None) -> AdvisorResult:
    """계좌 정보(watch real {계좌}) — AI 계좌 종합 점검 (쏠림 · 손실 리스크 · 기계적 조언, 최대 4줄)."""
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    if not cfg.get("enabled", True):
        return AdvisorResult(skipped="설정 off (portfolio_advisor.enabled)")
    if not pf.evaluated:
        return AdvisorResult(skipped="현재가를 조회한 종목이 없습니다")
    rules = {
        "loss_deadline_pct": float(cfg.get("loss_deadline_pct", -15)),
        "concentration_pct": float(cfg.get("concentration_pct", 20)),
    }
    data = portfolio_payload(pf, host=host, rules=rules)
    try:
        from trading.watch_real_depth import enrich_diagnosis_payload

        data = enrich_diagnosis_payload(data, pf, host=host)
    except Exception as exc:
        print(f"{LOG} depth enrich: {exc}", flush=True)
    return _run(
        "AI 계좌 종합 점검", pf.account, len(pf.evaluated), data,
        prompt=DIAGNOSIS_PROMPT, role="PB·리스크 전문가 · 쏠림·손실 리스크·기계적 조언", max_bullets=DIAGNOSIS_BULLETS, cfg=cfg,
    )


def diagnose_account(analysis) -> AdvisorResult:
    """계좌 분석(watch real anal {계좌}) — AI 매매 실행 지시 (추천 대응 액션 기준 주문 3줄, 물타기 금지)."""
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    if not cfg.get("enabled", True):
        return AdvisorResult(skipped="설정 off (portfolio_advisor.enabled)")
    if not analysis.rows:
        return AdvisorResult(skipped="현재가를 조회한 종목이 없습니다")
    return _run(
        "AI 매매 지시", analysis.portfolio.account, len(analysis.rows), analysis_payload(analysis),
        prompt=ACTION_PROMPT, role="기계적 리스크 관리자 · 액션 기반 3줄 · 물타기 금지", max_bullets=MAX_BULLETS, cfg=cfg,
    )
