"""
recm 7번째 항목 — AI 종합 점수 (Google Gemini).

규칙 기반 5개 항목 + 수급·공매도 심층(상위 종목) 채점이 끝난 종목들을 묶어 Gemini 에 보내고, 종목별
  score(1~5) · risk_flags(정해진 위험 신호 목록) · reason(한 줄 근거) 을 받는다.

최종 AI 점수 = AI 원점수 − 위험 신호 개수(최대 2) , 최소 1점
  → 위험 신호는 정해진 목록에서만 고르게 하여 결과를 검증·집계할 수 있게 한다.

AI 원점수 기준:
  5점: 추세·수급·거래량·모멘텀이 전략 방향과 강하게 일치, 과열 신호 적음
  4점: 대체로 긍정, 경미한 리스크
  3점: 긍정·부정 혼재, 방향성 불명확
  2점: 부정 우세 또는 과열·변동성 과대로 조정 위험 큼
  1점: 하락 추세·수급 이탈 등 뚜렷한 부정
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from trading.recm_scoring import STRATEGIES
from utils.gemini import extract_text, last_model_used, post_gemini

if TYPE_CHECKING:
    from trading.stock_recommender import StockScore

BATCH_SIZE = 15
BATCH_SLEEP_SEC = 1.0
MAX_FLAG_PENALTY = 2
_REASON_MAX = 80

RISK_FLAGS = {
    "단기과열": "RSI·스토캐스틱 과열 또는 짧은 기간 급등",
    "고점권": "60일 범위 최상단, 전고점 저항",
    "윗꼬리반복": "최근 캔들에 긴 윗꼬리 반복 (매도 압력)",
    "하락일대량거래": "하락하는 날 거래량 급증 (투매·물량 출회)",
    "수급이탈": "외국인·기관 동반 순매도 또는 매수 중단",
    "변동성과대": "일간 변동성이 과도해 손절 폭이 큼",
    "추세이탈": "주요 이평선(20·60일) 하향 이탈",
    "모멘텀약화": "가격은 오르나 RSI·거래량이 따라오지 못함 (다이버전스)",
}

_RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "score": {"type": "INTEGER"},
            "risk_flags": {
                "type": "ARRAY",
                "items": {"type": "STRING", "enum": list(RISK_FLAGS)},
            },
            "reason": {"type": "STRING"},
        },
        "required": ["code", "score", "risk_flags", "reason"],
    },
}


def _prompt_head(strategy: str) -> str:
    flags = "\n".join(f"- {k}: {v}" for k, v in RISK_FLAGS.items())
    style = (
        "추세추종: 강세 구간을 유지하며 오르는 종목을 선호. 고점권·과열 자체보다 추세 훼손을 경계."
        if strategy == "trend"
        else "눌림목: 상승 추세 속 조정 후 반등 초입을 선호. 이미 급등한 종목의 추격 매수를 경계."
    )
    return f"""당신은 한국 주식 기술적 분석가입니다. 아래 종목들 각각에 대해 향후 5~20거래일 단기 관점에서 평가하세요.

[매매 전략] {STRATEGIES.get(strategy, strategy)} — {style}

[score 기준 (1~5 정수)]
5: 추세·수급·거래량·모멘텀이 전략 방향과 강하게 일치하고 과열 신호가 적음
4: 대체로 긍정적이나 경미한 리스크
3: 긍정·부정 요인이 혼재하여 방향성이 불명확
2: 부정 요인 우세, 또는 과열·변동성 과대로 조정 위험이 큼
1: 하락 추세·수급 이탈 등 뚜렷한 부정

[risk_flags — 아래 목록에서 해당하는 것만, 없으면 빈 배열]
{flags}

[지침]
- 규칙 점수를 단순 평균하지 말고 최근 20일 일봉 흐름(캔들 모양·거래량)을 직접 보고 판단하세요.
- 시장 시황이 Bear 또는 Panic 이면 보수적으로 평가하세요.
- '수급·공매도 심층'이 있는 종목은 프로그램·공매도·대차·신용 흐름도 함께 고려하세요 (공매도·대차 급증, 외인·기관 동반 이탈은 수급이탈 신호).
- 제공된 데이터만 사용하고 뉴스·재무·업종 전망을 추측하지 마세요.
- reason 은 한국어 60자 이내 핵심 근거 한 문장.
- 입력된 모든 종목을 code 그대로 빠짐없이 JSON 배열로 반환하세요.

[종목 데이터]
"""


def _fmt_pct(value: float | None) -> str:
    return "-" if value is None else f"{value:+.1f}%"


def _stock_block(s: StockScore) -> str:
    m = s.metrics
    close = m.get("close") or 0
    pos = m.get("pos60")
    vol = m.get("vol20")
    lines = [
        f"[{s.code}] {s.name} (시장 시황: {s.regime_label or '알 수 없음'})",
        f"- 규칙 점수(각 5점): 수급 {s.supply}, 거래량 {s.volume}, 차트 {s.chart}, "
        f"RSI {s.rsi}, 스토캐스틱 {s.stoch}",
        f"- 가격: 종가 {close:,.0f} / 수익률 5일 {_fmt_pct(m.get('ret5'))} · 20일 "
        f"{_fmt_pct(m.get('ret20'))} · 60일 {_fmt_pct(m.get('ret60'))} / 60일 범위 내 위치 "
        f"{'-' if pos is None else f'{pos:.0f}%'} / 20일 일간변동성 "
        f"{'-' if vol is None else f'{vol:.1f}%'} / MA20 대비 {_fmt_pct(m.get('gap_ma20'))} / "
        f"ATR {_fmt_pct(m.get('atr_pct')).lstrip('+')}",
    ]
    for attr, label in (
        ("supply", "수급"),
        ("volume", "거래량"),
        ("chart", "차트"),
        ("rsi", "RSI"),
        ("stoch", "스토캐스틱"),
    ):
        lines.append(f"- {label}: {s.details.get(attr, '').replace(chr(10), ' | ')}")
    if s.flow_digest:
        lines.append(f"- 수급·공매도 심층(외인·기관·프로그램·공매도·대차·신용, 규칙 {s.flow}/5점): {s.flow_digest}")
    if s.ohlcv:
        lines.append("- 최근 일봉(월일 시/고/저/종 거래량): " + "; ".join(s.ohlcv))
    return "\n".join(lines)


def _request_batch(
    batch: list[StockScore], strategy: str
) -> tuple[dict[str, tuple[int, list[str], str]], str | None]:
    prompt = _prompt_head(strategy) + "\n\n".join(_stock_block(s) for s in batch)
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _RESPONSE_SCHEMA,
        },
    }
    payload, error = post_gemini(body, log_tag="recm-ai")
    if error:
        return {}, error
    assert payload is not None
    text, error = extract_text(payload)
    if error:
        return {}, error
    try:
        rows = json.loads(text or "[]")
    except json.JSONDecodeError as exc:
        return {}, f"AI 응답 JSON 파싱 실패: {exc}"

    out: dict[str, tuple[int, list[str], str]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code", "")).strip().lstrip("A")
        try:
            score = min(max(int(row.get("score")), 1), 5)
        except (TypeError, ValueError):
            continue
        flags = [
            f for f in dict.fromkeys(str(x).strip() for x in row.get("risk_flags") or [])
            if f in RISK_FLAGS
        ]
        reason = str(row.get("reason", "")).strip()[:_REASON_MAX]
        if code:
            out[code] = (score, flags, reason)
    return out, None


def apply_ai_scores(stocks: list[StockScore], strategy: str) -> str:
    """stocks 의 ai 점수·위험 신호·근거를 채운다. 반환: 보고서용 AI 상태 문구."""
    if not stocks:
        return ""
    errors: list[str] = []
    scored = 0
    for start in range(0, len(stocks), BATCH_SIZE):
        if start:
            time.sleep(BATCH_SLEEP_SEC)
        batch = stocks[start : start + BATCH_SIZE]
        results, error = _request_batch(batch, strategy)
        if error:
            errors.append(error)
        for s in batch:
            hit = results.get(s.code)
            if hit is None:
                s.details["ai"] = "AI 응답 없음 → AI 제외 항목으로 환산"
                continue
            raw, flags, reason = hit
            penalty = min(len(flags), MAX_FLAG_PENALTY)
            s.ai_raw = raw
            s.risk_flags = flags
            s.ai = max(1, raw - penalty)
            flag_text = f"위험 {len(flags)}개({', '.join(flags)})" if flags else "위험 신호 없음"
            calc = (
                f"AI 원점수 {raw} − {flag_text} → {s.ai}점"
                if penalty
                else f"AI 원점수 {raw}, {flag_text}"
            )
            s.details["ai"] = f"{calc}\n→ {reason or '(근거 없음)'}"
            scored += 1

    model = last_model_used() or "Gemini"
    if scored == 0:
        return f"[ERR] AI 평가 실패 → AI 제외 항목으로 환산 ({errors[0] if errors else '응답 없음'})"
    if scored < len(stocks):
        return f"AI 모델: {model} ({scored}/{len(stocks)}종목 평가, 미평가 종목은 AI 제외 항목으로 환산)"
    return f"AI 모델: {model}"
