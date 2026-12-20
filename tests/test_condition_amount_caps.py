"""조건식 전략별 매수 금액 상한 · 유동성 캡 단위 테스트.

python -m unittest tests.test_condition_amount_caps
"""

from __future__ import annotations

import asyncio
import re
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.auto_buy import BuyCandidate, cascade_orders, format_condition_amount_cap_report
from trading.condition_strategy import (
    calc_remaining_cond_cap,
    check_group_exposure_cap,
    resolve_amount_cap_krw,
    resolve_first_tranche_ratio,
    resolve_liquidity_cap_krw,
)
from trading.entry_guard import GuardResult
from trading.portfolio_manager import Portfolio, Position
from trading.portfolio_risk import RiskDecision


_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")

_CFG = {
    "amount_caps_enabled": True,
    "amount_cap_mode": "strict_min",
    "keep_stricter_amount_on_overlap": True,
    "reallocate_capped_remainder": True,
    "amount_caps_krw": {"단타": 30_000_000, "스윙": 50_000_000, "역매공파": 70_000_000},
    "max_adv_pct": {"단타": 1.0, "스윙": 1.5, "역매공파": 2.0},
    "group_max_amount_krw": {"단타": 0, "스윙": 0, "역매공파": 0},
    "first_tranche_ratio": {"단타": 1.0, "스윙": 0.6, "역매공파": 0.5},
    "min_order_amount_override_krw": {"단타": 100_000, "스윙": 100_000, "역매공파": 100_000},
}

_BUY_CFG = {
    "auto_place_above": 65,
    "min_order_amount_krw": 100000,
    "cascade_reallocate_unused": True,
    "target_budget_reclamp": True,
    "max_deposit_mode_threshold": 0.9,
    "max_deposit_first_tranche_ratio": 1.0,
    "max_soften_flags": 2,
    "risk_sizing_enabled": False,
    "risk_per_trade_pct": 1.0,
    "min_combined_scale": 0.30,
    "skip_outcome_log_enabled": False,
}

_NAMES = {"0": "스윙검색", "3": "단타돌파", "4": "역매공파"}


def _cand(**kw) -> BuyCandidate:
    base = dict(rank=1, code="005930", name="삼성전자", score=80, sd_score=70, avg_value=100_000.0, stop=5000)
    base.update(kw)
    return BuyCandidate(**base)


def _portfolio(assets: int = 500_000_000, positions: dict | None = None) -> Portfolio:
    p = Portfolio(deposit=assets, total_purchase=0)
    if positions:
        p.positions.update(positions)
        p.total_purchase = sum(pos.purchase for pos in p.positions.values())
        p.deposit = max(0, assets - p.total_purchase)
    return p


class ResolveAmountCapTest(unittest.TestCase):
    def test_strategy_caps_and_unmatched_default(self) -> None:
        self.assertEqual(
            resolve_amount_cap_krw(["3"], names_map=_NAMES, cfg=_CFG),
            (30_000_000, "단타", "COND_CAP_단타"),
        )
        self.assertEqual(
            resolve_amount_cap_krw(["0"], names_map=_NAMES, cfg=_CFG),
            (50_000_000, "스윙", "COND_CAP_스윙"),
        )
        self.assertEqual(
            resolve_amount_cap_krw(["4"], names_map=_NAMES, cfg=_CFG),
            (70_000_000, "역매공파", "COND_CAP_역매공파"),
        )
        cap, key, tag = resolve_amount_cap_krw(["9"], names_map=_NAMES, cfg=_CFG)
        self.assertIsNone(cap)
        self.assertEqual(key, "default")
        self.assertEqual(tag, "")

    def test_overlap_keeps_stricter_danta_cap(self) -> None:
        cap, key, tag = resolve_amount_cap_krw(
            ["0(스윙)", "3(단타)", "4(역매공파)"],
            names_map=_NAMES,
            cfg=_CFG,
        )
        self.assertEqual(cap, 30_000_000)
        self.assertEqual(key, "단타")
        self.assertEqual(tag, "COND_CAP_단타")

    def test_overlap_false_uses_primary_seq(self) -> None:
        cfg = {**_CFG, "keep_stricter_amount_on_overlap": False}
        cap, key, _tag = resolve_amount_cap_krw(
            ["0(스윙)", "3(단타)", "4(역매공파)"],
            names_map=_NAMES,
            cfg=cfg,
        )
        self.assertEqual(cap, 50_000_000)
        self.assertEqual(key, "스윙")

    def test_invalid_caps_and_missing_names_fail_safe(self) -> None:
        bad = {
            **_CFG,
            "amount_caps_krw": {"단타": -1, "스윙": "nope", "역매공파": 70_000_000},
        }
        cap, key, tag = resolve_amount_cap_krw(["3(단타)"], names_map={}, cfg=bad)
        self.assertIsNone(cap)
        self.assertEqual(tag, "")
        cap2, key2, tag2 = resolve_amount_cap_krw(["0"], names_map=None, cfg=_CFG)
        # names_map=None 이면 파일 로드. 파일이 없거나 번호 미매칭이면 default.
        if cap2 is None:
            self.assertEqual(key2, "default")
            self.assertEqual(tag2, "")
        cap3, key3, _ = resolve_amount_cap_krw(["알수없음"], names_map={}, cfg=_CFG)
        self.assertIsNone(cap3)
        self.assertEqual(key3, "default")
        cap4, key4, tag4 = resolve_amount_cap_krw(["4(역매공파)"], names_map={}, cfg=bad)
        self.assertEqual(cap4, 70_000_000)
        self.assertEqual(key4, "역매공파")
        self.assertEqual(tag4, "COND_CAP_역매공파")


class RemainingAndLiquidityTest(unittest.TestCase):
    def test_remaining_cond_cap_subtracts_held_and_pending(self) -> None:
        room = calc_remaining_cond_cap(70_000_000, 45_000_000, 10_000_000)
        self.assertEqual(room, 15_000_000)
        self.assertIsNone(calc_remaining_cond_cap(None, 1, 1))

    def test_liquidity_cap_and_fail_safe(self) -> None:
        self.assertEqual(resolve_liquidity_cap_krw(1_000_000_000, "단타", _CFG), 10_000_000)
        self.assertIsNone(resolve_liquidity_cap_krw(0, "단타", _CFG))
        self.assertIsNone(resolve_liquidity_cap_krw(None, "단타", _CFG))
        self.assertIsNone(resolve_liquidity_cap_krw(-5, "단타", _CFG))

    def test_first_tranche_ratios(self) -> None:
        self.assertEqual(resolve_first_tranche_ratio("단타", _CFG), 1.0)
        self.assertEqual(resolve_first_tranche_ratio("스윙", _CFG), 0.6)
        self.assertEqual(resolve_first_tranche_ratio("역매공파", _CFG), 0.5)
        self.assertIsNone(resolve_first_tranche_ratio("default", _CFG))

    def test_group_cap_disabled_by_default(self) -> None:
        alloc, hit = check_group_exposure_cap("단타", 20_000_000, 0, 0, _CFG)
        self.assertEqual(alloc, 20_000_000)
        self.assertFalse(hit)
        cfg = {**_CFG, "group_max_amount_krw": {"단타": 25_000_000, "스윙": 0, "역매공파": 0}}
        alloc2, hit2 = check_group_exposure_cap("단타", 20_000_000, 10_000_000, 0, cfg)
        self.assertTrue(hit2)
        self.assertEqual(alloc2, 15_000_000)


class CascadeAmountCapTest(unittest.TestCase):
    def test_min_order_skip_when_danta_room_exhausted(self) -> None:
        pos = Position("005930", "삼성전자", 2995, 10_000, 10_000, 29_950_000, 29_950_000)
        portfolio = _portfolio(500_000_000, {"005930": pos})
        c = _cand(cond_seqs=["3(단타)"], holding_krw=29_950_000)
        out = _run_cascade(
            [c],
            budget=50_000_000,
            deposit=200_000_000,
            room=100_000_000,
            portfolio=portfolio,
        )
        self.assertFalse(out[0].ordered)
        self.assertIn("단타 전략 최대 금액", out[0].skip)
        self.assertIn("잔여", out[0].skip)

    def test_strict_min_keeps_room_20pct_on_one_eok_account(self) -> None:
        c = _cand(cond_seqs=["4(역매공파)"], avg_value=100_000.0, stop=9900)
        portfolio = _portfolio(100_000_000)
        out = _run_cascade(
            [c],
            budget=100_000_000,
            deposit=100_000_000,
            room=20_000_000,
            portfolio=portfolio,
            price=10_000,
        )
        self.assertTrue(out[0].ordered, out[0].skip)
        self.assertLessEqual(out[0].amount, 20_000_000)
        self.assertIn("ROOM_20PCT", out[0].cap_reason)

    def test_adv_cap_clamps_danta_and_zero_avg_fail_safe(self) -> None:
        c = _cand(cond_seqs=["3(단타)"], avg_value=1000.0, stop=9900)  # 10억(백만원 단위)
        out = _run_cascade(
            [c],
            budget=80_000_000,
            deposit=300_000_000,
            room=100_000_000,
            portfolio=_portfolio(500_000_000),
            price=10_000,
        )
        self.assertTrue(out[0].ordered, out[0].skip)
        self.assertLessEqual(out[0].amount, 10_000_000)
        self.assertIn("ADV_CAP_단타", out[0].cap_reason)

        c2 = _cand(code="000660", name="SK하이닉스", cond_seqs=["3(단타)"], avg_value=0.0, stop=9900)
        out2 = _run_cascade(
            [c2],
            budget=80_000_000,
            deposit=300_000_000,
            room=100_000_000,
            portfolio=_portfolio(500_000_000),
            price=10_000,
        )
        self.assertTrue(out2[0].ordered, out2[0].skip)
        self.assertNotIn("ADV_CAP_", out2[0].cap_reason)
        self.assertGreater(out2[0].amount, 10_000_000)

    def test_capped_remainder_reallocates_to_next_rank(self) -> None:
        first = _cand(rank=1, code="005930", name="삼성전자", cond_seqs=["3(단타)"], avg_value=100_000.0, stop=9900)
        second = _cand(rank=2, code="000660", name="SK하이닉스", cond_seqs=[], avg_value=100_000.0, stop=9900)
        out = _run_cascade(
            [first, second],
            budget=50_000_000,
            deposit=300_000_000,
            room=100_000_000,
            portfolio=_portfolio(500_000_000),
            price=10_000,
        )
        self.assertTrue(out[0].ordered, out[0].skip)
        self.assertLessEqual(out[0].amount, 30_000_000)
        self.assertIn("COND_CAP_단타", out[0].cap_reason)
        self.assertTrue(out[1].ordered, out[1].skip)
        self.assertGreater(out[1].amount, 0)
        # 1순위가 3천만에 묶인 뒤 남은 예산이 2순위 share 로 넘어간다
        self.assertGreaterEqual(out[1].requested_alloc, 19_000_000)
        self.assertLessEqual(out[0].amount, 30_000_000)

    def test_report_is_emoji_free_and_shows_effective_cap(self) -> None:
        c = _cand(cond_seqs=["4(역매공파)"])
        c.cond_strategy_key = "역매공파"
        c.cond_max_amount_krw = 70_000_000
        c.qty = 1666
        c.price = 10_000
        c.ord_no = "1"
        c.cap_reason = "ROOM_20PCT"
        text = format_condition_amount_cap_report([c], 100_000_000, _portfolio(100_000_000))
        self.assertIn("[1] 전략별 매수 금액 상한 적용 내역", text)
        self.assertIn("strict_min", text)
        self.assertIn("설정상한", text)
        self.assertIn("ROOM_20PCT", text)
        self.assertIsNone(_EMOJI.search(text))


def _run_cascade(
    cands,
    *,
    budget: int,
    deposit: int,
    room: int,
    portfolio: Portfolio,
    price: int = 10000,
):
    def _eval(_p, _code, alloc, **_kw):
        return RiskDecision(action="ALLOW", requested=int(alloc), allowed=int(alloc))

    def _quote(_host, code):
        return price, price + 1000

    def _guard(*_a, **kw):
        code = _a[1] if len(_a) > 1 else kw.get("code", "005930")
        return GuardResult(code=str(code), name="", price=price, source="auto", disabled=True)

    def _send(_host, cand, _strategy="auto"):
        cand.ord_no = "1001"

    patches = [
        mock.patch("trading.auto_buy.get_auto_buy_settings", return_value=dict(_BUY_CFG)),
        mock.patch("utils.settings.get_auto_buy_settings", return_value=dict(_BUY_CFG)),
        mock.patch("utils.settings.get_condition_strategy_settings", return_value=dict(_CFG)),
        mock.patch("trading.condition_strategy.load_condition_names_file", return_value=dict(_NAMES)),
        mock.patch("trading.auto_buy.get_max_holdings", return_value=0),
        mock.patch("trading.auto_buy.get_market_status", return_value={}),
        mock.patch("trading.auto_buy._quote", side_effect=_quote),
        mock.patch("trading.auto_buy.get_warmup_scale", return_value=1.0),
        mock.patch("trading.auto_buy.check_entry", side_effect=_guard),
        mock.patch("trading.auto_buy._send_buy", side_effect=_send),
        mock.patch("trading.auto_buy._daily_buy_remaining", return_value=(None, None)),
        mock.patch("trading.portfolio_risk.risk_manager", return_value=SimpleNamespace(evaluate_buy=_eval)),
        mock.patch.object(Portfolio, "room", return_value=room),
        mock.patch("trading.entry_guard.get_entry_guard", return_value={"preflight_enabled": False}),
        mock.patch("utils.settings.get_entry_guard", return_value={"preflight_enabled": False, "near_miss_scale": 0.5}),
        mock.patch("trading.auto_buy.ORDER_INTERVAL_SEC", 0),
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
