"""키움 auto 보유 포지션 장중 Gemini 리뷰 — 직접 주문 없음 (문구·제안만).

watch real 의 portfolio_advisor 와 같은 Gemini 경로. auto_stop 하한선·confirm_sec 경로와 분리.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from trading.portfolio_advisor import AdvisorResult, _run, clean_bullets

LOG = "[auto-position-advisor]"

AUTO_BOOK_PROMPT = """당신은 20년 경력의 국내 주식 운용역입니다. 키움 자동매매 계좌의 보유 포지션 JSON을 보고
수익률 극대화·손실 최소화를 위한 장중 점검을 하세요.

입력에는 종목별 수익률·비중·auto_stop(손절·익절 단계·고점)·분할매수 단계가 있습니다.

판단 원칙:
- auto_stop 하한선(-8% 등)과 이미 등록된 손절/트레일은 규칙이 집행한다. 그것을 무시하거나 물타기를 권하지 않는다.
- 테시스 붕괴(큰 손실+약한 모멘텀 정성 판단), 과다 비중, 익절 구간 방치, 기회비용(자금 묶임)을 지적한다.
- 신규 매수·추가 매수(물타기) 금지. 매도·비중축소·보유유지 제안만.
- 각 bullet 은 '[제안매도]', '[비중축소]', '[보유]', '[리스크]' 중 하나로 시작. 최대 4줄, 120자, 한국어, 이모지 없음.
- 주문은 사용자가 auto sell / 수동으로 한다. '즉시 시장가 전송'처럼 시스템이 이미 주문했다고 쓰지 않는다.
- 반드시 JSON {"bullets": ["...", "..."]} 형식으로만 답한다."""


@dataclass
class AutoBookReview:
    diagnosis: AdvisorResult
    positions: int = 0
    run_at: datetime = field(default_factory=datetime.now)

    def format(self) -> str:
        lines = [
            f"auto 포지션 AI 리뷰 · {self.run_at:%m/%d %H:%M} · {self.positions}종목",
        ]
        d = self.diagnosis
        if d.skipped:
            lines.append(f"* SKIP: {d.skipped}")
            return "\n".join(lines)
        for b in d.bullets:
            lines.append(f"* {b}")
        if d.model:
            lines.append(f"> model {d.model} · 주문 없음 · 필요 시 auto sell")
        return "\n".join(lines)


def auto_book_payload(host: str) -> dict:
    """키움 잔고 + auto_stop + fractional → Gemini 입력."""
    from trading import auto_stop
    from trading.fractional_manager import manager as fractional
    from trading.portfolio_manager import get_portfolio
    from utils.settings import get_portfolio_advisor

    pf = get_portfolio(host, refresh=True)
    stops = {e.stk_cd: e for e in auto_stop.list_stops()}
    rules = get_portfolio_advisor()
    positions = []
    for code, pos in pf.positions.items():
        st = stops.get(code)
        frac = fractional.get(code)
        avg = float(pos.avg_price or 0)
        price = float(pos.price or 0)
        ret = ((price / avg) - 1.0) * 100 if avg > 0 and price > 0 else 0.0
        assets = pf.market_assets or pf.total_assets
        weight = (pos.evaluation / assets * 100) if assets else 0.0
        row = {
            "code": code,
            "name": pos.name or code,
            "qty": int(pos.qty),
            "avg_price": round(avg),
            "price": round(price),
            "return_pct": round(ret, 2),
            "weight_pct": round(weight, 2),
            "value_krw": round(pos.evaluation),
        }
        if st is not None:
            row["auto_stop"] = {
                "stage": st.stage,
                "stop_price": st.stop_price,
                "high_water": st.high_water,
                "tp1": st.tp1,
                "tp2": st.tp2,
            }
        if frac is not None:
            row["fractional"] = {
                "buy_step": frac.buy_step,
                "sell_step": frac.sell_step,
            }
        positions.append(row)
    positions.sort(key=lambda r: r.get("weight_pct", 0), reverse=True)
    return {
        "account": "키움auto",
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "summary": {
            "total_assets_krw": round(pf.market_assets),
            "stock_value_krw": round(pf.equity_value),
            "positions": len(positions),
        },
        "positions": positions,
        "rules": {
            "loss_deadline_pct": float(rules.get("loss_deadline_pct", -15)),
            "concentration_pct": float(rules.get("concentration_pct", 20)),
            "note": "auto_stop hard_floor 는 규칙 집행 — AI가 우회·취소 지시 금지",
        },
    }


def diagnose_auto_book(host: str) -> AdvisorResult:
    from utils.settings import get_auto_position_advisor

    cfg = get_auto_position_advisor()
    if not cfg.get("enabled", True):
        return AdvisorResult(skipped="설정 off (auto_position_advisor.enabled)")
    data = auto_book_payload(host)
    n = int((data.get("summary") or {}).get("positions") or 0)
    if n <= 0:
        return AdvisorResult(skipped="보유 종목 없음")
    # portfolio_advisor._run 설정 키 호환
    advisor_cfg = {
        "timeout_sec": cfg.get("timeout_sec", 60),
        "total_timeout_sec": cfg.get("total_timeout_sec", 150),
        "thinking_level": cfg.get("thinking_level", "low"),
        "enabled": True,
    }
    return _run(
        "auto 포지션 리뷰",
        "키움auto",
        n,
        data,
        prompt=AUTO_BOOK_PROMPT,
        role="운용역 · 보유 점검 · 물타기 금지 · 주문 없음",
        max_bullets=4,
        cfg=advisor_cfg,
    )


def run_review(host: str) -> AutoBookReview:
    data_n = 0
    try:
        data_n = len(auto_book_payload(host).get("positions") or [])
    except Exception:
        pass
    diagnosis = diagnose_auto_book(host)
    if not diagnosis.skipped and diagnosis.bullets:
        diagnosis.bullets = clean_bullets(diagnosis.bullets, 4)
    return AutoBookReview(diagnosis=diagnosis, positions=data_n)
