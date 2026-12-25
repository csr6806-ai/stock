"""한투 자동매수 드리프트·1R·최소주문·스킵감사 정합.
python -m unittest tests.test_kis_auto_buy_parity
"""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace
from unittest import mock

from kis.kis_auto_buy import KisAutoBuyResult, KisBuyRow, format_auto_buy_report, run_auto_buy
from kis.kis_buy_guards import KisGateOutcome


class _Item:
    def __init__(self, code: str, score: int = 80) -> None:
        self.total = score
        self.data = SimpleNamespace(stk_cd=code, label=code)


def _kis_cfg(**extra) -> dict:
    base = {
        "recmtotal_max": 15,
        "enforce_entry_guard": True,
        "enforce_portfolio_risk": False,
        "kis_max_order_drift_pct": 1.5,
        "kis_risk_sizing_enabled": False,
        "kis_min_order_amount_krw": 100_000,
        "kis_skip_audit_enabled": True,
    }
    base.update(extra)
    return base


def _gate(*, blocked: bool = False, qty: int = 10, alloc: int = 200_000) -> KisGateOutcome:
    return KisGateOutcome(
        blocked=blocked,
        qty=0 if blocked else qty,
        alloc=0 if blocked else alloc,
        guard_status="block" if blocked else "pass",
        guard_detail="손익비 부족" if blocked else "",
    )


class KisAutoBuyParityTest(unittest.TestCase):
    def _run(self, codes, *, prices, snaps, kis_extra=None, gate=None, budget=1_000_000, audit=None):
        items = {code: _Item(code, 90 - i) for i, code in enumerate(codes)}

        def _score(code, name="", **_kw):
            return items[code]

        def _price(code):
            return {"output": {"stck_prpr": str(prices[code])}}

        def _snap(code, name=""):
            return SimpleNamespace(price=snaps[code])

        patches = [
            mock.patch("kis.kis_auto_buy.KisTotalItem", _Item),
            mock.patch("kis.kis_auto_buy.score_stock_kis", side_effect=_score),
            mock.patch("kis.kis_auto_buy._deposit", return_value=50_000_000),
            mock.patch("kis.kis_auto_buy.inquire_price", side_effect=_price),
            mock.patch("kis.kis_auto_buy.build_guard_snapshot", side_effect=_snap),
            mock.patch("kis.kis_auto_buy.inquire_psbl_buy_qty", return_value=10_000),
            mock.patch("kis.kis_auto_buy.load_kis_portfolio", return_value=None),
            mock.patch("kis.kis_auto_buy.try_markets", return_value={}),
            mock.patch("kis.kis_auto_buy.note_entry_success"),
            mock.patch("kis.kis_auto_buy.time.sleep"),
            mock.patch(
                "kis.kis_auto_buy.get_auto_buy_settings",
                return_value={
                    "min_score": 60,
                    "max_stocks": 5,
                    "risk_sizing_stop_max_pct": 6.0,
                    "risk_sizing_enabled": True,
                    "risk_per_trade_pct": 1.0,
                    "risk_sizing_min_scale": 0.3,
                },
            ),
            mock.patch("kis.kis_auto_buy.get_kis", return_value=_kis_cfg(**(kis_extra or {}))),
            mock.patch(
                "kis.kis_auto_buy.evaluate_kis_buy_gates",
                side_effect=gate or (lambda *a, **k: _gate(qty=k.get("qty", 10), alloc=k.get("alloc", 0))),
            ),
            mock.patch(
                "kis.kis_auto_buy.order_cash_buy",
                return_value=SimpleNamespace(order_no="ORD"),
            ),
        ]
        if audit is not None:
            patches.append(mock.patch("kis.kis_auto_buy._write_kis_skip_audit", side_effect=audit))
        started = [p.start() for p in patches]
        self.addCleanup(lambda: [p.stop() for p in patches])
        order = started[-2] if audit is None else started[-3]
        result = run_auto_buy(budget, "1", codes=list(codes))
        return result, order

    def test_drift_guard_blocks_above_1_5_pct(self) -> None:
        result, order = self._run(
            ["AAA", "BBB"],
            prices={"AAA": 10000, "BBB": 10000},
            snaps={"AAA": 10180, "BBB": 10000},
            budget=1_000_000,
        )
        first = result.rows[0]
        self.assertEqual(first.cap_reason, "DRIFT_UP")
        self.assertEqual(first.qty, 0)
        self.assertIn("드리프트", first.skip)
        self.assertAlmostEqual(first.drift_pct or 0.0, 1.8, places=2)
        self.assertEqual(order.call_count, 1)
        self.assertEqual(order.call_args.args[0], "BBB")
        second = result.rows[1]
        self.assertEqual(second.ord_no, "ORD")
        self.assertGreater(second.qty, 0)

    def test_drift_guard_allows_small_or_negative_drift(self) -> None:
        up, order_up = self._run(
            ["AAA"],
            prices={"AAA": 10000},
            snaps={"AAA": 10060},
        )
        self.assertEqual(up.rows[0].ord_no, "ORD")
        self.assertNotIn(up.rows[0].cap_reason, ("DRIFT_UP", "DRIFT_DOWN", "DRIFT_GUARD"))
        self.assertAlmostEqual(up.rows[0].drift_pct or 0.0, 0.6, places=2)
        self.assertEqual(order_up.call_count, 1)

        down, order_down = self._run(
            ["BBB"],
            prices={"BBB": 10000},
            snaps={"BBB": 9950},
        )
        self.assertEqual(down.rows[0].ord_no, "ORD")
        self.assertAlmostEqual(down.rows[0].drift_pct or 0.0, -0.5, places=2)
        self.assertEqual(order_down.call_count, 1)

    def test_1r_risk_cap_limits_allocation(self) -> None:
        seen = {}

        def _gate_fn(*_a, **kwargs):
            seen["alloc"] = kwargs.get("alloc")
            return _gate(qty=kwargs.get("qty", 1), alloc=kwargs.get("alloc", 0))

        result, order = self._run(
            ["AAA"],
            prices={"AAA": 10000},
            snaps={"AAA": 10000},
            kis_extra={"kis_risk_sizing_enabled": True, "kis_min_order_amount_krw": 10_000},
            gate=_gate_fn,
            budget=30_000_000,
        )
        self.assertEqual(result.rows[0].cap_reason, "1R_CAP")
        self.assertLess(seen["alloc"], 30_000_000)
        self.assertEqual(order.call_count, 1)

    def test_min_order_skips_dust_preserves_budget(self) -> None:
        result, order = self._run(
            ["DUST", "OK"],
            prices={"DUST": 200000, "OK": 10000},
            snaps={"DUST": 200000, "OK": 10000},
            kis_extra={"kis_min_order_amount_krw": 100_000, "kis_risk_sizing_enabled": False},
            budget=250_000,
        )
        # DUST: 배정 125,000원으로 1주(200,000) 불가 → 최소주문 스킵, 예산은 유지
        dust = result.rows[0]
        self.assertEqual(dust.cap_reason, "MIN_ORDER")
        self.assertFalse(dust.ord_no)
        self.assertEqual(order.call_count, 1)
        self.assertEqual(order.call_args.args[0], "OK")

    def test_skip_audit_failure_never_breaks_orders(self) -> None:
        def _boom(*_a, **_k):
            raise OSError("disk full")

        result, order = self._run(
            ["AAA", "BBB"],
            prices={"AAA": 10000, "BBB": 10000},
            snaps={"AAA": 10180, "BBB": 10000},
            audit=_boom,
        )
        self.assertEqual(result.rows[0].cap_reason, "DRIFT_UP")
        self.assertEqual(result.rows[1].ord_no, "ORD")
        self.assertEqual(order.call_count, 1)

    def test_kis_buy_row_backward_compat(self) -> None:
        row = KisBuyRow("005930", "삼성전자", 70)
        self.assertIsNone(row.drift_pct)
        self.assertEqual(row.cap_reason, "")
        self.assertEqual(row.qty, 0)

    def test_kis_report_emoji_free(self) -> None:
        res = KisAutoBuyResult(
            budget=30_000_000,
            deposit=52_000_000,
            cond_seq="1",
            rows=[
                KisBuyRow(
                    "005930",
                    "삼성전자",
                    80,
                    qty=120,
                    price=72500,
                    ord_no="1",
                    drift_pct=0.28,
                    cap_reason="1R_CAP",
                ),
                KisBuyRow(
                    "035720",
                    "카카오",
                    70,
                    skip="가격 드리프트 초과 (+1.84%)",
                    cap_reason="DRIFT_GUARD",
                    drift_pct=1.84,
                ),
            ],
        )
        text = format_auto_buy_report(res)
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("*", text)
        self.assertIn("-", text)
        self.assertIn(">", text)
        self.assertIn("1R_CAP", text)
        self.assertIn("DRIFT_GUARD", text)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF]", text))


if __name__ == "__main__":
    unittest.main()
