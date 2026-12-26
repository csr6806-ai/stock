"""auto_sell 비정상 응답 · 긴급 재정렬 · 체결가 손익 · 예산 1% 경계."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from trading.auto_sell import (
    Holding,
    PendingSell,
    SellBudgetGateResult,
    SellBudgetSlice,
    SellExecution,
    apply_sell_pending_budget_detail,
    execute_pending,
    format_sell_budget_gate_report,
    run_diagnosis,
    _record_sell_pnl,
    _send_sell,
    _update_fills,
)


def _order(**kw) -> PendingSell:
    base = dict(
        code="005930",
        name="삼성전자",
        qty=10,
        avg_price=10000,
        price=9000,
        score=80,
        sell_type="절대 손절",
        thirds=3,
        held_qty=10,
    )
    base.update(kw)
    return PendingSell(**base)


def _cfg(**kw):
    base = {
        "sell_budget_gate": True,
        "sell_budget_pct": 35,
        "sell_budget_exempt_max_tier": 0,
        "sell_budget_emergency_bypass": True,
        "sell_budget_partial_slice": True,
        "sell_budget_min_slice_qty": 1,
        "urgency_sort": True,
    }
    base.update(kw)
    return base


class ReturnCodeGuardTest(unittest.TestCase):
    def _send(self, response):
        order = _order()
        ex = SellExecution(order, qty=10, held_qty=10)
        entry = SimpleNamespace(code=order.code, qty=10)
        with patch("trading.auto_sell.auto_stop.remove_stop", return_value=entry), patch(
            "trading.auto_sell.auto_stop.restore_stop"
        ) as restore, patch("trading.auto_sell.fn_kt10001", return_value=response), patch(
            "trading.auto_sell.fractional.register_sell"
        ), patch("utils.sell_cooldown.record_sell"), patch(
            "trading.trade_log.register_order"
        ):
            _send_sell("host", ex)
        return ex, restore

    def test_missing_return_code_is_failure_and_restores_stop(self) -> None:
        for response in ({"ord_no": "1"}, {"return_code": None, "ord_no": "1"}, {"return_code": "", "ord_no": "1"}):
            ex, restore = self._send(response)
            self.assertTrue(ex.error)
            self.assertIn("return_code 누락", ex.error)
            self.assertFalse(ex.ok)
            restore.assert_called()

    def test_zero_return_code_succeeds(self) -> None:
        ex, restore = self._send({"return_code": "0", "ord_no": "123"})
        self.assertEqual(ex.error, "")
        self.assertEqual(ex.ord_no, "123")
        restore.assert_not_called()


class EscalateResortTest(unittest.TestCase):
    def test_escalated_second_order_is_sent_first(self) -> None:
        first = _order(code="000001", name="일반", sell_type="비중 축소", price=10000, avg_price=10000)
        second = _order(code="000002", name="급락", sell_type="비중 축소", price=10000, avg_price=10000)
        captured: list[str] = []

        def fake_fresh(_host, orders):
            orders[1].escalate = True
            orders[1].urgency_tier = 0
            return list(orders), []

        async def fake_send_all(_host, execs, _on_fail):
            captured.extend(ex.order.code for ex in execs)

        holdings = [
            Holding("000001", "일반", 10, 10000, 10000),
            Holding("000002", "급락", 10, 10000, 10000),
        ]
        with patch("trading.auto_sell.market_closed_reason", return_value=None), patch(
            "trading.auto_sell.filter_pending_freshness", side_effect=fake_fresh
        ), patch("trading.auto_sell.fetch_holdings", return_value=holdings), patch(
            "trading.auto_sell._send_all", side_effect=fake_send_all
        ), patch("trading.auto_sell.FILL_CHECK_TRIES", 0), patch(
            "trading.auto_sell._record_sell_pnl"
        ):
            execute_pending("host", [first, second])
        self.assertEqual(captured[0], "000002")


class FillPricePnlTest(unittest.TestCase):
    def test_profit_fill_does_not_record_loss_from_diagnosis_price(self) -> None:
        order = _order(price=9000, avg_price=10000)
        ex = SellExecution(order, qty=10, held_qty=10, ord_no="11")
        rows = {"cntr": [{"ord_no": "11", "cntr_qty": "10", "cntr_pric": "10100"}]}
        with patch("trading.auto_sell.fn_ka10076", return_value=rows), patch(
            "utils.sell_cooldown.record_loss_sell"
        ) as loss, patch("trading.safety_guard.record_trade_result") as trade:
            _update_fills("host", [ex])
        loss.assert_not_called()
        trade.assert_called_once_with(order.code, loss=False)
        self.assertTrue(ex.pnl_recorded)

    def test_loss_fill_records_even_if_diagnosis_price_was_profit(self) -> None:
        order = _order(price=10100, avg_price=10000)
        ex = SellExecution(order, qty=10, held_qty=10, ord_no="12")
        rows = {"cntr": [{"ord_no": "12", "cntr_qty": "10", "cntr_pric": "9800"}]}
        with patch("trading.auto_sell.fn_ka10076", return_value=rows), patch(
            "utils.sell_cooldown.record_loss_sell"
        ) as loss, patch("trading.safety_guard.record_trade_result") as trade:
            _update_fills("host", [ex])
        loss.assert_called_once_with(order.code)
        trade.assert_called_once_with(order.code, loss=True)

    def test_missing_fill_price_falls_back_to_diagnosis_price_once(self) -> None:
        order = _order(price=9000, avg_price=10000)
        ex = SellExecution(order, qty=10, held_qty=10, ord_no="13")
        with patch("utils.sell_cooldown.record_loss_sell") as loss, patch(
            "trading.safety_guard.record_trade_result"
        ) as trade:
            _record_sell_pnl(ex)
            _record_sell_pnl(ex)
        loss.assert_called_once_with(order.code)
        trade.assert_called_once_with(order.code, loss=True)


class BudgetBoundaryTest(unittest.TestCase):
    def test_one_percent_is_not_read_as_full_budget(self) -> None:
        order = _order(qty=1, held_qty=1, price=10000)
        holdings = [SimpleNamespace(code="005930", qty=100, price=10000)]
        with patch("trading.auto_sell.get_auto_sell_settings", return_value=_cfg(sell_budget_pct=1.0)), patch(
            "trading.deferred_sell.record_defer_outcome"
        ):
            gate = apply_sell_pending_budget_detail([order], holdings)
        self.assertAlmostEqual(gate.cap_pct, 1.0)

        with patch("trading.auto_sell.get_auto_sell_settings", return_value=_cfg(sell_budget_pct=0.35)), patch(
            "trading.deferred_sell.record_defer_outcome"
        ):
            gate35 = apply_sell_pending_budget_detail([order], holdings)
        self.assertAlmostEqual(gate35.cap_pct, 35.0)

    def test_partial_slice_records_deferred_remainder(self) -> None:
        crit = _order(code="A", name="손절", qty=300, held_qty=300, price=10000, avg_price=10000)
        crit.urgency_tier = 0
        rebal = _order(code="B", name="리밸", qty=250, held_qty=250, price=10000, avg_price=10000, sell_type="리밸런싱")
        rebal.kind = "rebalance"
        rebal.urgency_tier = 3
        holdings = [
            SimpleNamespace(code="A", qty=300, price=10000),
            SimpleNamespace(code="B", qty=250, price=10000),
            SimpleNamespace(code="Z", qty=450, price=10000),
        ]
        with patch("trading.auto_sell.get_auto_sell_settings", return_value=_cfg(sell_budget_pct=40.0)), patch(
            "trading.deferred_sell.record_defer_outcome"
        ) as rec:
            gate = apply_sell_pending_budget_detail([crit, rebal], holdings)
        self.assertEqual(gate.slices[0].deferred_qty, 150)
        statuses = [c.kwargs.get("status") for c in rec.call_args_list]
        self.assertIn("budget_deferred", statuses)
        qtys = [c.kwargs.get("qty") for c in rec.call_args_list if c.kwargs.get("code") == "B"]
        self.assertIn(150, qtys)

    def test_report_shows_slice_and_full_defer_together(self) -> None:
        detail = SellBudgetGateResult(
            kept=[],
            deferred=[_order(code="B", name="전량이연")],
            used_pct=34.2,
            cap_pct=35.0,
            exempt_n=1,
            slices=[SellBudgetSlice("A", "분할", 7, 4, 3)],
        )
        text = format_sell_budget_gate_report(detail)
        self.assertIn("분할", text)
        self.assertIn("전량 이연", text)
        self.assertIn("전량이연", text)


class PlanRefPriceTest(unittest.TestCase):
    def test_diagnosis_sets_plan_ref_price_from_holding_price(self) -> None:
        holding = Holding("005930", "삼성전자", 10, 12345, 10000)
        opp = SimpleNamespace(
            verdict="매도 강력 권장",
            name="삼성전자",
            price=12000,
            top_score=88,
            sell_type="절대 손절",
            sell_thirds=3,
            event_exit="",
        )

        async def fake_diag(*_a, **_k):
            return [(holding, opp)]

        with patch("trading.auto_sell.fetch_holdings", return_value=[holding]), patch(
            "trading.auto_sell.fractional.reconcile"
        ), patch("trading.auto_sell.fractional.get", return_value=None), patch(
            "trading.auto_sell.get_market_status", return_value={}
        ), patch("trading.auto_sell._diagnose", side_effect=fake_diag), patch(
            "trading.auto_sell.trade_block_reason", return_value=""
        ), patch("trading.auto_sell.market_closed_reason", return_value="장마감"), patch(
            "trading.signal_log.record_sell_decisions"
        ), patch("trading.deferred_sell.save_deferred", return_value="d1"):
            result = run_diagnosis("host", code="005930")
        self.assertEqual(len(result.pending), 1)
        self.assertEqual(result.pending[0].plan_ref_price, float(holding.price))
        self.assertEqual(result.pending[0].price, 12000)


if __name__ == "__main__":
    unittest.main()
