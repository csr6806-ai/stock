"""소액 매수(약 1만원) 방지 — 최소주문·유동성 캡·과소 잔고.

python -m unittest tests.test_tiny_buy_amount
"""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.auto_buy import BuyCandidate, _candidate_avg_value, cascade_orders
from trading.entry_guard import GuardResult
from trading.portfolio_manager import Portfolio, _fetch
from trading.portfolio_risk import RiskDecision


_BUY = {
    "auto_place_above": 65,
    "min_order_amount_krw": 100000,
    "cascade_reallocate_unused": False,
    "target_budget_reclamp": True,
    "max_deposit_mode_threshold": 0.9,
    "max_deposit_first_tranche_ratio": 1.0,
    "max_soften_flags": 2,
    "risk_sizing_enabled": False,
    "risk_per_trade_pct": 1.0,
    "risk_sizing_min_scale": 0.3,
    "risk_sizing_stop_max_pct": 6.0,
    "min_combined_scale": 0.30,
    "skip_outcome_log_enabled": False,
}
_COND = {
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
_NAMES = {"3": "단타돌파"}


def _run(cand, portfolio, *, budget, deposit, price=8000, daily=None):
    def _eval(_p, _code, alloc, **_kw):
        return RiskDecision(action="ALLOW", requested=int(alloc), allowed=int(alloc))

    def _send(_host, c, _strategy="auto"):
        c.ord_no = "1"

    patches = [
        mock.patch("trading.auto_buy.get_auto_buy_settings", return_value=dict(_BUY)),
        mock.patch("utils.settings.get_auto_buy_settings", return_value=dict(_BUY)),
        mock.patch("utils.settings.get_condition_strategy_settings", return_value=dict(_COND)),
        mock.patch("trading.condition_strategy.load_condition_names_file", return_value=dict(_NAMES)),
        mock.patch("trading.auto_buy.get_max_holdings", return_value=0),
        mock.patch("trading.auto_buy.get_market_status", return_value={}),
        mock.patch("trading.auto_buy._quote", return_value=(price, price + 500)),
        mock.patch("trading.auto_buy.get_warmup_scale", return_value=1.0),
        mock.patch(
            "trading.auto_buy.check_entry",
            return_value=GuardResult(code=cand.code, name="", price=price, source="auto", disabled=True),
        ),
        mock.patch("trading.auto_buy._send_buy", side_effect=_send),
        mock.patch(
            "trading.auto_buy._daily_buy_remaining",
            return_value=(daily, 50.0 if daily is not None else None),
        ),
        mock.patch("trading.portfolio_risk.risk_manager", return_value=SimpleNamespace(evaluate_buy=_eval)),
        mock.patch("trading.entry_guard.get_entry_guard", return_value={"preflight_enabled": False}),
        mock.patch("utils.settings.get_entry_guard", return_value={"preflight_enabled": False}),
        mock.patch("trading.auto_buy.ORDER_INTERVAL_SEC", 0),
    ]
    for p in patches:
        p.start()
    try:
        asyncio.run(cascade_orders("h", [cand], budget, 0, portfolio, deposit=deposit))
    finally:
        for p in reversed(patches):
            p.stop()
    return cand


class TinyBuyGuardTest(unittest.TestCase):
    def test_weight_room_about_10000_does_not_order(self) -> None:
        # 총자산 5만원이면 종목당 20% = 1만원. 예전에는 1주가 그대로 접수됐다.
        portfolio = Portfolio(deposit=50_000, total_purchase=0)
        cand = BuyCandidate(1, "123456", "소액", 80, 70, 5000.0, 7000, cond_seqs=[])
        out = _run(cand, portfolio, budget=90_000_000, deposit=90_000_000, price=8000)
        self.assertFalse(out.ord_no)
        self.assertEqual(out.qty, 0)
        self.assertIn("최소주문금액", out.skip)

    def test_daily_remainder_below_min_order_does_not_order(self) -> None:
        portfolio = Portfolio(deposit=90_000_000, total_purchase=0)
        cand = BuyCandidate(1, "123456", "잔여", 80, 70, 5000.0, 7000, cond_seqs=[])
        out = _run(cand, portfolio, budget=90_000_000, deposit=90_000_000, price=8000, daily=12_000)
        self.assertFalse(out.ord_no)
        self.assertIn("최소주문금액", out.skip)

    def test_danta_adv_cap_near_10000_does_not_order(self) -> None:
        # avg_value 1.0(백만원) × 단타 1% = 1만원
        portfolio = Portfolio(deposit=90_000_000, total_purchase=0)
        cand = BuyCandidate(1, "123456", "박리", 80, 70, 1.0, 7000, cond_seqs=["3"])
        out = _run(cand, portfolio, budget=90_000_000, deposit=90_000_000, price=8000)
        self.assertFalse(out.ord_no)
        self.assertIn("최소주문금액", out.skip)

    def test_normal_account_still_orders_above_min(self) -> None:
        portfolio = Portfolio(deposit=90_000_000, total_purchase=0)
        cand = BuyCandidate(1, "123456", "정상", 80, 70, 5000.0, 7000, cond_seqs=[])
        out = _run(cand, portfolio, budget=90_000_000, deposit=90_000_000, price=8000)
        self.assertTrue(out.ord_no, out.skip)
        self.assertGreaterEqual(out.amount, 100_000)


class AvgValueFallbackTest(unittest.TestCase):
    def test_chart_liquidity_replaces_implausibly_small_investor_avg(self) -> None:
        item = SimpleNamespace(
            data=SimpleNamespace(investor=[SimpleNamespace(value=1, provisional=False)]),
            chart=SimpleNamespace(liquidity=SimpleNamespace(avg_value_mil=5000.0)),
        )
        self.assertEqual(_candidate_avg_value(item), 5000.0)

    def test_investor_avg_kept_when_close_to_chart(self) -> None:
        item = SimpleNamespace(
            data=SimpleNamespace(investor=[SimpleNamespace(value=4800, provisional=False)]),
            chart=SimpleNamespace(liquidity=SimpleNamespace(avg_value_mil=5000.0)),
        )
        self.assertEqual(_candidate_avg_value(item), 4800.0)


class PortfolioAssetFloorTest(unittest.TestCase):
    def test_fetch_uses_position_purchase_and_d2_when_header_is_tiny(self) -> None:
        body = {
            "return_code": 0,
            "d2_entra": "000000012550",
            "entr": "000000012550",
            "tot_pur_amt": "000000030000",
            "tot_est_amt": "000000040000",
            "prsm_dpst_aset_amt": "000000052550",
            "stk_acnt_evlt_prst": [
                {
                    "stk_cd": "A123456",
                    "stk_nm": "소액",
                    "rmnd_qty": "1",
                    "avg_prc": "8000",
                    "cur_prc": "8000",
                    "pur_amt": "8000",
                    "evlt_amt": "8000",
                }
            ],
        }
        with mock.patch("api.kt00004.fn_kt00004", return_value=body), mock.patch(
            "utils.account.get_api_account_number", return_value="12345678"
        ), mock.patch("api.kt00001.fetch_d2_deposit", return_value=90_000_000), mock.patch(
            "trading.portfolio_manager._d2_cache", {}
        ):
            portfolio = _fetch("https://example.test")
        self.assertEqual(portfolio.deposit, 90_000_000)
        self.assertGreaterEqual(portfolio.total_purchase, 8_000)
        self.assertGreaterEqual(portfolio.weight_cap, 18_000_000)


if __name__ == "__main__":
    unittest.main()
