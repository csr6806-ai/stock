"""자동매수 min_combined_scale 폴백 통일 · 배정 상한사유 단위 테스트."""

from __future__ import annotations

import asyncio
import re
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.auto_buy import (
    DEFAULT_MIN_COMBINED_SCALE,
    BuyCandidate,
    cascade_orders,
    evaluate_compound_soften,
    format_sizing_cap_summary,
)
from trading.entry_guard import GuardResult
from trading.portfolio_manager import Portfolio
from trading.portfolio_risk import RiskDecision


_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")

_BUY_CFG = {
    "auto_place_above": 65,
    "min_order_amount_krw": 100000,
    "cascade_reallocate_unused": False,
    "target_budget_reclamp": True,
    "max_deposit_mode_threshold": 0.9,
    "max_deposit_first_tranche_ratio": 1.0,
    "max_soften_flags": 2,
    "risk_sizing_enabled": True,
    "risk_per_trade_pct": 1.0,
    "risk_sizing_min_scale": 0.3,
    "risk_sizing_stop_max_pct": 6.0,
    "skip_outcome_log_enabled": False,
}


def _cand(**kw) -> BuyCandidate:
    base = dict(rank=1, code="005930", name="삼성전자", score=80, sd_score=70, avg_value=1000.0, stop=9400)
    base.update(kw)
    return BuyCandidate(**base)


def _portfolio(assets: int = 100_000_000) -> Portfolio:
    return Portfolio(deposit=assets, total_purchase=0)


class FallbackUnifyTest(unittest.TestCase):
    def test_min_combined_scale_fallback_unified_at_0_20(self) -> None:
        self.assertEqual(DEFAULT_MIN_COMBINED_SCALE, 0.20)
        c = _cand(score=70)
        c.soften_reasons = ["STALE_SIGNAL"]
        c.scale_factors = {"STALE_SIGNAL": 0.32}
        cfg = {"max_soften_flags": 2, "soften_hard_skip_score_below": 72}
        allowed, combined, code = evaluate_compound_soften(c, cfg)
        self.assertTrue(allowed)
        self.assertAlmostEqual(combined, 0.32)
        self.assertEqual(code, "")

        placed = _run_cascade(
            [_cand(score=70)],
            budget=10_000_000,
            deposit=5_000_000,
            cfg={**_BUY_CFG},  # min_combined_scale 생략
            soften=("STALE_SIGNAL", 0.32),
            room=10_000_000,
            warmup=1.0,
            daily_left=None,
        )
        self.assertFalse(placed[0].skip)
        self.assertTrue(placed[0].ordered)


class CapReasonTest(unittest.TestCase):
    def test_cap_reason_tags_1r_and_room(self) -> None:
        # 100M · 비중 20% = 20M · 손절 6% · 1R 1% → 약 16.66M
        c = _cand(stop=9400)  # 10000 대비 6%
        out = _run_cascade(
            [c],
            budget=100_000_000,
            deposit=100_000_000,
            cfg=dict(_BUY_CFG),
            room=20_000_000,
            warmup=1.0,
            daily_left=None,
            price=10000,
        )
        self.assertTrue(out[0].ordered, out[0].skip)
        self.assertIn("ROOM_20PCT", out[0].cap_reason)
        self.assertIn("1R_CAP", out[0].cap_reason)
        self.assertGreater(out[0].amount, 16_000_000)
        self.assertLessEqual(out[0].amount, 16_700_000)

    def test_cap_reason_tags_warmup_scale(self) -> None:
        c = _cand(stop=9800)
        out = _run_cascade(
            [c],
            budget=10_000_000,
            deposit=1_000_000,
            cfg={**_BUY_CFG, "risk_sizing_enabled": False},
            room=10_000_000,
            warmup=0.5,
            daily_left=None,
            price=10000,
        )
        self.assertTrue(out[0].ordered, out[0].skip)
        self.assertIn("WARMUP_SCALE", out[0].cap_reason)

    def test_cap_reason_tags_combined_scale(self) -> None:
        c = _cand(score=80, stop=9800)
        out = _run_cascade(
            [c],
            budget=10_000_000,
            deposit=1_000_000,
            cfg={**_BUY_CFG, "risk_sizing_enabled": False, "min_combined_scale": 0.30},
            room=10_000_000,
            warmup=1.0,
            daily_left=None,
            price=10000,
            soften=("STALE_SIGNAL", 0.5),
        )
        self.assertTrue(out[0].ordered, out[0].skip)
        self.assertIn("COMBINED_SCALE", out[0].cap_reason)

    def test_cap_reason_tags_daily_buy_cap_trim(self) -> None:
        c = _cand(stop=9800)
        out = _run_cascade(
            [c],
            budget=100_000_000,
            deposit=100_000_000,
            cfg={**_BUY_CFG, "risk_sizing_enabled": False},
            room=20_000_000,
            warmup=1.0,
            daily_left=10_000_000,
            price=10000,
        )
        self.assertTrue(out[0].ordered, out[0].skip)
        self.assertIn("DAILY_BUY_CAP", out[0].cap_reason)
        self.assertTrue(out[0].daily_cap_trimmed)
        self.assertLessEqual(out[0].amount, 10_000_000)

    def test_zero_budget_or_missing_daily_cap_fail_safe(self) -> None:
        c = _cand()
        out = _run_cascade(
            [c],
            budget=0,
            deposit=0,
            cfg=dict(_BUY_CFG),
            room=0,
            warmup=1.0,
            daily_left=None,
            price=10000,
        )
        self.assertEqual(out[0].qty, 0)
        text = format_sizing_cap_summary(out, 0, None)
        self.assertIn("집행률 0.0%", text)

    def test_buy_candidate_backward_compatible_defaults(self) -> None:
        c = BuyCandidate(1, "005930", "삼성전자", 70, 60, 100.0, 9000)
        self.assertEqual(c.cap_reason, "")
        self.assertEqual(c.requested_alloc, 0)
        self.assertFalse(c.daily_cap_trimmed)

    def test_sizing_summary_emoji_free(self) -> None:
        c = _cand()
        c.qty = 1666
        c.price = 10000
        c.ord_no = "1"
        c.cap_reason = "ROOM_20PCT>1R_CAP"
        c.risk_stop_pct = 6.0
        text = format_sizing_cap_summary([c], 100_000_000, _portfolio())
        self.assertIn("====================", text)
        self.assertIn("[1] 자동매수 배정금액 및 상한사유 요약", text)
        self.assertIn("* 기준 예산:", text)
        self.assertIn("- 일일 한도:", text)
        self.assertIn("- 1위 삼성전자(005930): 최종", text)
        self.assertIn("계좌 20% 한도 → 1회 손절 한도 6%", text)
        self.assertIn("> 요약: 종목마다 요청액에서 20% 여력·분할·리스크·감액을 차례로 적용한 최종 금액", text)
        self.assertIsNone(_EMOJI.search(text))


def _run_cascade(
    cands,
    *,
    budget: int,
    deposit: int,
    cfg: dict,
    room: int,
    warmup: float,
    daily_left: int | None,
    price: int = 10000,
    soften: tuple[str, float] | None = None,
):
    portfolio = _portfolio(max(budget, deposit, 1) if (budget or deposit) else 0)
    if budget == 0 and deposit == 0:
        portfolio = Portfolio(deposit=0, total_purchase=0)

    def _eval(_p, _code, alloc, **_kw):
        return RiskDecision(action="ALLOW", requested=int(alloc), allowed=int(alloc))

    guard = GuardResult(code="005930", name="삼성전자", price=price, source="auto", disabled=True)

    def _send(_host, c, _strategy="auto"):
        c.ord_no = "1001"

    if soften:
        for c in cands:
            c.soften_reasons = [soften[0]]
            c.scale_factors = {soften[0]: soften[1]}

    patches = [
        mock.patch("trading.auto_buy.get_auto_buy_settings", return_value=dict(cfg)),
        mock.patch("utils.settings.get_auto_buy_settings", return_value=dict(cfg)),
        mock.patch("trading.auto_buy.get_max_holdings", return_value=0),
        mock.patch("trading.auto_buy.get_market_status", return_value={}),
        mock.patch("trading.auto_buy._quote", return_value=(price, price + 1000)),
        mock.patch("trading.auto_buy.get_warmup_scale", return_value=warmup),
        mock.patch("trading.auto_buy.check_entry", return_value=guard),
        mock.patch("trading.auto_buy._send_buy", side_effect=_send),
        mock.patch("trading.auto_buy._daily_buy_remaining", return_value=(daily_left, 50.0 if daily_left is not None else None)),
        mock.patch("trading.portfolio_risk.risk_manager", return_value=SimpleNamespace(evaluate_buy=_eval)),
        mock.patch.object(Portfolio, "room", return_value=room),
        mock.patch("trading.entry_guard.get_entry_guard", return_value={"preflight_enabled": False}),
        mock.patch("utils.settings.get_entry_guard", return_value={"preflight_enabled": False, "near_miss_scale": 0.5}),
    ]
    for p in patches:
        p.start()
    try:
        asyncio.run(cascade_orders("h", cands, budget, 0, portfolio, deposit=deposit))
    finally:
        for p in reversed(patches):
            p.stop()
    return cands


if __name__ == "__main__":
    unittest.main()
