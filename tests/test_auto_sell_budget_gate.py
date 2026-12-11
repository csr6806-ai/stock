"""매도 예산 게이트 — 긴급 티어 예외 · 후순위 분할 슬라이싱."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from trading.auto_sell import (
    PendingSell,
    apply_sell_pending_budget_detail,
    format_sell_budget_gate_report,
)
from utils import settings as st


def _cfg(**kw):
    base = {
        "sell_budget_gate": True,
        "sell_budget_pct": 40.0,
        "sell_budget_exempt_max_tier": 0,
        "sell_budget_partial_slice": True,
        "sell_budget_min_slice_qty": 1,
        "urgency_sort": True,
    }
    base.update(kw)
    return base


class Tier0ExemptTest(unittest.TestCase):
    def test_tier0_alone_over_cap_still_kept(self) -> None:
        # equity 10M · tier0 50% notional → 상한 40% 초과해도 예외 통과
        crit = PendingSell("A", "급락", 500, 10000, 10000, 90, "절대 손절", 3, 500)
        crit.urgency_tier = 0
        holdings = [
            SimpleNamespace(code="A", qty=500, price=10000),
            SimpleNamespace(code="Z", qty=500, price=10000),
        ]  # equity 10M
        with patch("trading.auto_sell.get_auto_sell_settings", return_value=_cfg()):
            gate = apply_sell_pending_budget_detail([crit], holdings)
        self.assertEqual(len(gate.kept), 1)
        self.assertEqual(gate.kept[0].code, "A")
        self.assertEqual(gate.deferred, [])
        self.assertEqual(gate.exempt_n, 1)
        self.assertAlmostEqual(gate.used_pct, 50.0, places=1)


class PartialSliceTest(unittest.TestCase):
    def test_tier0_then_tier3_slice(self) -> None:
        # equity 10M · cap 40%
        # tier0 30% → used 30, remain 10
        # tier3 25% → slice to 10% (qty)
        crit = PendingSell("A", "손절", 300, 10000, 10000, 90, "최후 손절", 3, 300)
        crit.urgency_tier = 0
        rebal = PendingSell("B", "리밸", 250, 10000, 10000, 40, "리밸런싱", 3, 250, kind="rebalance")
        rebal.urgency_tier = 3
        holdings = [
            SimpleNamespace(code="A", qty=300, price=10000),
            SimpleNamespace(code="B", qty=250, price=10000),
            SimpleNamespace(code="Z", qty=450, price=10000),
        ]  # 10M
        with patch("trading.auto_sell.get_auto_sell_settings", return_value=_cfg()):
            gate = apply_sell_pending_budget_detail([crit, rebal], holdings)
        self.assertEqual(gate.exempt_n, 1)
        self.assertEqual(len(gate.slices), 1)
        self.assertEqual(gate.slices[0].code, "B")
        # remain 10% of 10M = 1M → 100주
        self.assertEqual(gate.slices[0].kept_qty, 100)
        self.assertEqual(gate.slices[0].deferred_qty, 150)
        kept_b = next(p for p in gate.kept if p.code == "B")
        self.assertEqual(kept_b.qty, 100)
        def_b = next(p for p in gate.deferred if p.code == "B")
        self.assertEqual(def_b.qty, 150)

    def test_remain_zero_full_defer(self) -> None:
        crit = PendingSell("A", "손절", 400, 10000, 10000, 90, "절대 손절", 3, 400)
        crit.urgency_tier = 0  # 40% → used=40, remain=0
        mid = PendingSell("B", "축소", 50, 10000, 10000, 55, "비중 축소", 1, 50)
        mid.urgency_tier = 4
        holdings = [
            SimpleNamespace(code="A", qty=400, price=10000),
            SimpleNamespace(code="B", qty=50, price=10000),
            SimpleNamespace(code="Z", qty=550, price=10000),
        ]
        with patch("trading.auto_sell.get_auto_sell_settings", return_value=_cfg()):
            gate = apply_sell_pending_budget_detail([crit, mid], holdings)
        self.assertEqual([p.code for p in gate.kept], ["A"])
        self.assertEqual([p.code for p in gate.deferred], ["B"])
        self.assertEqual(gate.slices, [])

    def test_equity_zero_failsafe(self) -> None:
        p = PendingSell("A", "x", 10, 10000, 10000, 50, "비중 축소", 1, 10)
        with patch("trading.auto_sell.get_auto_sell_settings", return_value=_cfg()):
            gate = apply_sell_pending_budget_detail([p], holdings=[], equity=0)
        self.assertEqual(len(gate.kept), 1)
        self.assertEqual(gate.deferred, [])


class ReportFormatTest(unittest.TestCase):
    def test_report_no_emoji(self) -> None:
        from trading.auto_sell import SellBudgetGateResult, SellBudgetSlice

        detail = SellBudgetGateResult(
            kept=[],
            deferred=[],
            used_pct=35.0,
            cap_pct=40.0,
            exempt_n=1,
            slices=[SellBudgetSlice("005930", "삼성전자", 100, 40, 60)],
        )
        text = format_sell_budget_gate_report(detail)
        self.assertIn("[1] 매도 예산 게이트 및 긴급 손절 우선집행", text)
        self.assertIn("긴급 손절 예외 통과: 1건", text)
        self.assertIn("삼성전자(005930) 100주 -> 40주 실행 / 60주 이연", text)
        self.assertIn("긴급 손절 차단 방지", text)
        self.assertNotIn("🚨", text)


class SettingsFallbackTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
        default = root / "settings-default.json"
        settings = root / "settings.json"
        shutil.copy(src, default)
        data = json.loads(default.read_text(encoding="utf-8"))
        for k in (
            "sell_budget_exempt_max_tier",
            "sell_budget_partial_slice",
            "sell_budget_min_slice_qty",
        ):
            data.get("auto_sell", {}).pop(k, None)
        def_data = json.loads(default.read_text(encoding="utf-8"))
        for k in (
            "sell_budget_exempt_max_tier",
            "sell_budget_partial_slice",
            "sell_budget_min_slice_qty",
        ):
            def_data.get("auto_sell", {}).pop(k, None)
        default.write_text(json.dumps(def_data, ensure_ascii=False), encoding="utf-8")
        settings.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self._st = patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings)
        self._st.start()

    def tearDown(self) -> None:
        self._st.stop()
        self._tmp.cleanup()

    def test_missing_keys_fallback(self) -> None:
        cfg = st.get_auto_sell_settings()
        self.assertEqual(cfg["sell_budget_exempt_max_tier"], 0)
        self.assertTrue(cfg["sell_budget_partial_slice"])
        self.assertEqual(cfg["sell_budget_min_slice_qty"], 1)


if __name__ == "__main__":
    unittest.main()
