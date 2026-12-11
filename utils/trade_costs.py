"""매매 비용(수수료·거래세·슬리피지) 순수 계산 헬퍼.

매수 수량·세후 손익·본절가·손익비 왕복비용에 공통 사용. 외부 API 호출 없음.
"""

from __future__ import annotations

from typing import Any

_DEFAULTS = {
    "buy_fee_pct": 0.015,
    "sell_fee_pct": 0.015,
    "sell_tax_pct": 0.18,
    "slippage_pct": 0.09,
}


def get_trade_costs(cfg: dict | None = None) -> dict:
    """trade_costs 설정 (settings-default 폴백)."""
    merged = dict(_DEFAULTS)
    try:
        from utils.settings import load_json, load_settings, DEFAULT_FILE

        defaults = load_json(DEFAULT_FILE).get("trade_costs", {})
        if isinstance(defaults, dict):
            merged.update(defaults)
        current = load_settings().get("trade_costs", {})
        if isinstance(current, dict):
            merged.update(current)
    except Exception:
        pass
    if isinstance(cfg, dict):
        for k in _DEFAULTS:
            if k in cfg:
                merged[k] = cfg[k]
    out: dict[str, float] = {}
    for key, default in _DEFAULTS.items():
        try:
            out[key] = max(0.0, float(merged.get(key, default)))
        except (TypeError, ValueError):
            out[key] = float(default)
    return out


def max_affordable_qty(alloc: int, unit_price: int, cfg: dict | None = None) -> int:
    """매수 수수료 포함 alloc 이내 최대 정수 수량."""
    try:
        budget = int(alloc)
        price = int(unit_price)
    except (TypeError, ValueError):
        return 0
    if budget <= 0 or price <= 0:
        return 0
    c = get_trade_costs(cfg)
    effective = price * (1.0 + c["buy_fee_pct"] / 100.0)
    if effective <= 0:
        return 0
    return int(budget // effective)


def net_return_pct(buy_price: float, sell_price: float, cfg: dict | None = None) -> float:
    """세후 순수익률 % = (세후매도대금 − 세후매수원가) / 세후매수원가 × 100."""
    try:
        buy = float(buy_price)
        sell = float(sell_price)
    except (TypeError, ValueError):
        return 0.0
    if buy <= 0:
        return 0.0
    c = get_trade_costs(cfg)
    cost_basis = buy * (1.0 + c["buy_fee_pct"] / 100.0)
    proceeds = sell * (1.0 - (c["sell_fee_pct"] + c["sell_tax_pct"]) / 100.0)
    if cost_basis <= 0:
        return 0.0
    return (proceeds - cost_basis) / cost_basis * 100.0


def net_pnl_won(
    buy_price: float,
    sell_price: float,
    qty: int,
    cfg: dict | None = None,
) -> int:
    """수수료·세금 차감 후 원화 순손익."""
    try:
        buy = float(buy_price)
        sell = float(sell_price)
        n = int(qty)
    except (TypeError, ValueError):
        return 0
    if n <= 0 or buy <= 0:
        return 0
    c = get_trade_costs(cfg)
    buy_cost = buy * n * (1.0 + c["buy_fee_pct"] / 100.0)
    sell_net = sell * n * (1.0 - (c["sell_fee_pct"] + c["sell_tax_pct"]) / 100.0)
    return int(round(sell_net - buy_cost))


def breakeven_sell_price(
    entry_price: int,
    extra_pct: float = 0.0,
    cfg: dict | None = None,
) -> int:
    """순수익이 extra_pct% 이상이 되는 최소 KRX 호가(올림)."""
    from utils.krx_tick import align_krx_price_up
    import math

    try:
        entry = int(entry_price)
        extra = float(extra_pct)
    except (TypeError, ValueError):
        return max(0, int(entry_price or 0))
    if entry <= 0:
        return 0
    c = get_trade_costs(cfg)
    buy_mult = 1.0 + c["buy_fee_pct"] / 100.0
    sell_mult = 1.0 - (c["sell_fee_pct"] + c["sell_tax_pct"]) / 100.0
    if sell_mult <= 0:
        return entry
    raw = entry * buy_mult * (1.0 + max(0.0, extra) / 100.0) / sell_mult
    return align_krx_price_up(math.ceil(round(raw, 4)))


def roundtrip_cost_pct(include_slippage: bool = True, cfg: dict | None = None) -> float:
    """왕복 총비용 % (매수수수료+매도수수료+거래세[+슬리피지])."""
    c = get_trade_costs(cfg)
    total = c["buy_fee_pct"] + c["sell_fee_pct"] + c["sell_tax_pct"]
    if include_slippage:
        total += c["slippage_pct"]
    return total


def format_costs_summary_header(cfg: dict | None = None) -> list[str]:
    """텔레그램 비용 기준 헤더 줄."""
    c = get_trade_costs(cfg)
    return [
        f"* 적용 비용 기준: 매수 {c['buy_fee_pct']:.3f}% / "
        f"매도 {c['sell_fee_pct']:.3f}% / 거래세 {c['sell_tax_pct']:.3f}%"
    ]


def format_net_vs_gross_line(
    buy_price: float,
    sell_price: float,
    qty: int = 1,
    cfg: dict | None = None,
) -> str:
    """명목 대비 세후 한 줄."""
    try:
        buy = float(buy_price)
        sell = float(sell_price)
    except (TypeError, ValueError):
        return "* 명목 대비 세후 손익: 가격 정보 없음"
    if buy <= 0:
        return "* 명목 대비 세후 손익: 평단 없음"
    gross = (sell / buy - 1.0) * 100.0
    net = net_return_pct(buy, sell, cfg)
    q = max(1, int(qty))
    cost_won = int(round((sell - buy) * q - net_pnl_won(buy, sell, q, cfg)))
    return (
        f"* 명목 대비 세후 손익: 명목 {gross:+.2f}% -> 세후 {net:+.2f}% "
        f"(비용 -{abs(cost_won):,}원)"
    )


def format_trade_costs_report(
    trips: list[Any] | None = None,
    *,
    samples: list[tuple[float, float, int]] | None = None,
    cfg: dict | None = None,
) -> str:
    """매매 비용 반영 손익 요약 블록 (이모지 없음)."""
    from trading.report_format import SEP

    c = get_trade_costs(cfg)
    lines = [
        SEP,
        "[1] 매매 비용(수수료·세금) 반영 손익 요약",
        f"* 적용 비용 기준: 매수 {c['buy_fee_pct']:.3f}% / "
        f"매도 {c['sell_fee_pct']:.3f}% / 거래세 {c['sell_tax_pct']:.3f}%",
    ]
    flipped = 0
    if trips:
        gross_sum = 0.0
        net_sum = 0.0
        cost_sum = 0
        n = 0
        for t in trips:
            buy = float(getattr(t, "entry_price", 0) or 0)
            sell = float(getattr(t, "exit_price", 0) or 0)
            qty = int(getattr(t, "qty", 1) or 1)
            if buy <= 0 or sell <= 0:
                continue
            gross = (sell / buy - 1.0) * 100.0
            net = net_return_pct(buy, sell, cfg)
            gross_sum += gross
            net_sum += net
            cost_sum += int(round((sell - buy) * qty - net_pnl_won(buy, sell, qty, cfg)))
            n += 1
            if gross >= 0 and net < 0:
                flipped += 1
        if n:
            lines.append(
                f"* 명목 대비 세후 손익: 명목 {gross_sum / n:+.2f}% -> 세후 {net_sum / n:+.2f}% "
                f"(비용 -{abs(cost_sum):,}원)"
            )
        else:
            lines.append("* 명목 대비 세후 손익: 표본 없음")
    elif samples:
        buy, sell, qty = samples[0]
        lines.append(format_net_vs_gross_line(buy, sell, qty, cfg))
        for b, s, q in samples:
            g = (s / b - 1.0) * 100.0 if b else 0.0
            nret = net_return_pct(b, s, cfg)
            if g >= 0 and nret < 0:
                flipped += 1
    else:
        lines.append("* 명목 대비 세후 손익: 표본 없음")
    lines.append(f"- 실질 승패 전환: 명목 보합/소폭 수익 중 세후 손실 {flipped}건")
    lines.append("> 요약: 매수 수량·청산 승패·복기 기대값 전 구간 세후 기준 통일 완료")
    lines.append(SEP)
    return "\n".join(lines)
