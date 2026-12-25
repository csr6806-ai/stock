"""한투 자동매수 psbl·수량상한·양방향 드리프트·예외 격리.  python -m unittest tests.test_kis_auto_buy_guards_parity"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from kis.kis_auto_buy import KisBuyRow, _write_kis_skip_audit, run_auto_buy
from kis.kis_buy_guards import evaluate_kis_buy_gates
from trading.portfolio_manager import Portfolio
from utils.trade_costs import max_affordable_qty


class _Item:
    def __init__(self, code: str, score: int = 80) -> None:
        self.total = score
        self.data = SimpleNamespace(stk_cd=code, label=code)


def _kis_cfg(**extra) -> dict:
    base = {
        "recmtotal_max": 15,
        "enforce_entry_guard": False,
        "enforce_portfolio_risk": True,
        "kis_max_order_drift_pct": 1.5,
        "kis_risk_sizing_enabled": False,
        "kis_min_order_amount_krw": 10_000,
        "kis_skip_audit_enabled": True,
        "guard_fail_closed": True,
        "portfolio_missing_policy": "soft_half",
    }
    base.update(extra)
    return base


class KisAutoBuyGuardParityTest(unittest.TestCase):
    def _run(self, codes, *, prices, snaps, psbl=10_000, order_side=None, score_side=None, kis_extra=None):
        items = {code: _Item(code, 90 - i) for i, code in enumerate(codes)}

        def _score(code, name="", **_kw):
            if score_side:
                return score_side(code)
            return items[code]

        def _price(code):
            if isinstance(prices.get(code), Exception):
                raise prices[code]
            return {"output": {"stck_prpr": str(prices[code])}}

        def _snap(code, name=""):
            return SimpleNamespace(price=snaps[code])

        order = mock.Mock(return_value=SimpleNamespace(order_no="ORD"))
        if order_side is not None:
            order.side_effect = order_side
        patches = [
            mock.patch("kis.kis_auto_buy.KisTotalItem", _Item),
            mock.patch("kis.kis_auto_buy.score_stock_kis", side_effect=_score),
            mock.patch("kis.kis_auto_buy._deposit", return_value=50_000_000),
            mock.patch("kis.kis_auto_buy.inquire_price", side_effect=_price),
            mock.patch("kis.kis_auto_buy.build_guard_snapshot", side_effect=_snap),
            mock.patch("kis.kis_auto_buy.inquire_psbl_buy_qty", return_value=psbl),
            mock.patch(
                "kis.kis_auto_buy.load_kis_portfolio",
                return_value=Portfolio(deposit=10_000_000, total_purchase=0, positions={}),
            ),
            mock.patch("kis.kis_auto_buy.try_markets", return_value={"regime": "neutral"}),
            mock.patch("kis.kis_auto_buy.note_entry_success"),
            mock.patch("kis.kis_auto_buy.time.sleep"),
            mock.patch(
                "kis.kis_auto_buy.get_auto_buy_settings",
                return_value={"min_score": 60, "max_stocks": 5, "risk_sizing_stop_max_pct": 6.0},
            ),
            mock.patch("kis.kis_auto_buy.get_kis", return_value=_kis_cfg(**(kis_extra or {}))),
            mock.patch(
                "kis.kis_auto_buy.evaluate_kis_buy_gates",
                side_effect=lambda *a, **k: SimpleNamespace(
                    blocked=False,
                    qty=k.get("qty", 1),
                    alloc=k.get("alloc", 0),
                    scale=1.0,
                    guard_status="pass",
                    guard_detail="",
                    rr=None,
                    guard=None,
                ),
            ),
            mock.patch("kis.kis_auto_buy.order_cash_buy", order),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return run_auto_buy(1_000_000, "1", codes=list(codes)), order

    def test_psbl_zero_never_orders(self) -> None:
        result, order = self._run(["AAA"], prices={"AAA": 10000}, snaps={"AAA": 10000}, psbl=0)
        self.assertEqual(result.rows[0].cap_reason, "PSBL_ZERO")
        self.assertEqual(result.rows[0].skip, "주문가능수량 0")
        order.assert_not_called()

    def test_loop_isolates_one_symbol_error(self) -> None:
        calls = {"n": 0}

        def _order(code, qty):
            calls["n"] += 1
            if code == "BBB":
                raise RuntimeError("quote boom")
            return SimpleNamespace(order_no=f"O{calls['n']}")

        result, order = self._run(
            ["AAA", "BBB", "CCC"],
            prices={"AAA": 10000, "BBB": 10000, "CCC": 10000},
            snaps={"AAA": 10000, "BBB": 10000, "CCC": 10000},
            order_side=_order,
        )
        self.assertEqual(result.rows[0].ord_no, "O1")
        self.assertIn("RuntimeError", result.rows[1].error)
        self.assertTrue(result.rows[2].ord_no)
        self.assertEqual(order.call_count, 3)

    def test_bidirectional_drift_and_ref_price(self) -> None:
        audit_rows = []

        def _audit(row, *, reason):
            audit_rows.append(row)

        with mock.patch("kis.kis_auto_buy._write_kis_skip_audit", side_effect=_audit):
            down, order_down = self._run(
                ["DDD"],
                prices={"DDD": 10000},
                snaps={"DDD": 9750},
            )
        self.assertEqual(down.rows[0].cap_reason, "DRIFT_DOWN")
        order_down.assert_not_called()
        self.assertEqual(audit_rows[0].ref_price, 10000)
        self.assertEqual(audit_rows[0].live_price, 9750)

        pull, order_pull = self._run(
            ["PPP"],
            prices={"PPP": 10000},
            snaps={"PPP": 9880},
        )
        self.assertEqual(pull.rows[0].ord_no, "ORD")
        self.assertAlmostEqual(pull.rows[0].drift_pct or 0.0, -1.2, places=2)
        order_pull.assert_called_once()

        up, order_up = self._run(
            ["UUU"],
            prices={"UUU": 10000},
            snaps={"UUU": 10150},
        )
        self.assertEqual(up.rows[0].cap_reason, "DRIFT_UP")
        order_up.assert_not_called()


class KisGateQtyAndRiskTest(unittest.TestCase):
    def test_qty_cap_and_fee_fn_are_preserved(self) -> None:
        cfg = _kis_cfg(enforce_portfolio_risk=False)

        def _fee_qty(alloc, price):
            return 4

        with (
            mock.patch("kis.kis_buy_guards.get_kis", return_value=cfg),
            mock.patch("kis.kis_buy_guards.get_entry_guard", return_value={"near_miss_scale": 0.5}),
        ):
            out = evaluate_kis_buy_gates(
                "005930",
                "삼성전자",
                price=10000,
                qty=20,
                alloc=200_000,
                portfolio=Portfolio(deposit=10_000_000, total_purchase=0, positions={}),
                max_qty_cap=3,
                qty_fn=_fee_qty,
            )
        self.assertFalse(out.blocked)
        self.assertEqual(out.qty, 3)
        self.assertLess(out.qty, 200_000 // 10000)

    def test_equal_allowed_does_not_claim_trim(self) -> None:
        cfg = _kis_cfg(enforce_entry_guard=False)
        decision = SimpleNamespace(rejected=False, action="allow", allowed=100_000, message="")
        mgr = mock.Mock()
        mgr.evaluate_buy.return_value = decision
        with (
            mock.patch("kis.kis_buy_guards.get_kis", return_value=cfg),
            mock.patch("kis.kis_buy_guards.risk_manager", return_value=mgr),
        ):
            out = evaluate_kis_buy_gates(
                "005930",
                "삼성전자",
                price=10000,
                qty=10,
                alloc=100_000,
                portfolio=Portfolio(deposit=10_000_000, total_purchase=0, positions={}),
            )
        self.assertNotIn("비중 축소", out.guard_detail)
        self.assertEqual(out.guard_status, "pass")

        decision.allowed = 80_000
        with (
            mock.patch("kis.kis_buy_guards.get_kis", return_value=cfg),
            mock.patch("kis.kis_buy_guards.risk_manager", return_value=mgr),
        ):
            trimmed = evaluate_kis_buy_gates(
                "005930",
                "삼성전자",
                price=10000,
                qty=10,
                alloc=100_000,
                portfolio=Portfolio(deposit=10_000_000, total_purchase=0, positions={}),
            )
        self.assertEqual(trimmed.guard_status, "soft")
        self.assertIn("비중 축소", trimmed.guard_detail)

    def test_missing_portfolio_soft_half(self) -> None:
        cfg = _kis_cfg(enforce_entry_guard=False)
        with (
            mock.patch("kis.kis_buy_guards.get_kis", return_value=cfg),
            mock.patch(
                "kis.kis_buy_guards.kis_auto_buy_settings",
                return_value={"portfolio_missing_policy": "soft_half"},
            ),
            mock.patch("builtins.print") as printed,
        ):
            out = evaluate_kis_buy_gates(
                "005930",
                "삼성전자",
                price=10000,
                qty=10,
                alloc=100_000,
                portfolio=None,
            )
        self.assertAlmostEqual(out.scale, 0.5)
        self.assertEqual(out.guard_status, "soft")
        self.assertTrue(any("portfolio_missing_policy" in str(c) for c in printed.call_args_list))

    def test_audit_writes_regime_and_soften(self) -> None:
        row = KisBuyRow("005930", "삼성전자", 80, price=10100, ref_price=10000, live_price=10100)
        row.regime = "risk_off"
        row.soften_reasons = ["거래량"]
        row.cap_reason = "DRIFT_UP"
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "buy_skip_audit.jsonl"
            with (
                mock.patch("kis.kis_auto_buy.get_kis", return_value=_kis_cfg()),
                mock.patch("trading.auto_buy._SKIP_AUDIT", target),
            ):
                _write_kis_skip_audit(row, reason="상방")
            payload = json.loads(target.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(payload["ref_price"], 10000)
        self.assertEqual(payload["live_price"], 10100)
        self.assertEqual(payload["regime"], "risk_off")
        self.assertEqual(payload["soften_reasons"], ["거래량"])

    def test_max_affordable_is_below_plain_division(self) -> None:
        plain = 200_000 // 10000
        self.assertLessEqual(max_affordable_qty(200_000, 10000), plain)


if __name__ == "__main__":
    unittest.main()
