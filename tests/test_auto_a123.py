"""A1 final_take_mode · A2 merge_scale_in · A3 defer 재진단.  python -m unittest tests.test_auto_a123"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading.auto_sell import Holding, PendingSell
from trading.auto_stop import StopEntry, decide, register_stop
from utils import settings as st


def _trail_cfg(**extra) -> dict:
    return {
        "confirm_sec": 60,
        "tp_confirm_sec": 0,  # A12 off — 기존 즉시 익절 테스트 유지
        "breakeven_pct": 0.3,
        "trail_k": [1.2, 1.0, 0.8],
        "trail_tiers_pct": [10.0, 20.0],
        "trail_min_pct": 2.0,
        "trail_max_pct": 6.0,
        "final_take_mode": "partial_trail",
        **extra,
    }


class FinalTakeModeTest(unittest.TestCase):
    def _entry(self, **kw) -> StopEntry:
        e = StopEntry(
            stk_cd="005930",
            stk_nm="삼성전자",
            qty=9,
            stop_price=65000,
            entry_price=70000,
            ord_no="1",
            registered_at="2026-01-01T00:00:00",
            status="held",
            tp1=72000,
            tp2=84000,
            stage=1,
            base_qty=9,
            high_water=80000,
            atr_pct=3.0,
        )
        for k, v in kw.items():
            setattr(e, k, v)
        return e

    def test_partial_trail_default(self) -> None:
        e = self._entry()
        reason, qty = decide(e, 85000, 9, now=100.0, opening=False, cfg=_trail_cfg())
        self.assertEqual(reason, "tp2")
        self.assertEqual(qty, 3)  # 9//3

    def test_full_mode_sells_all(self) -> None:
        e = self._entry()
        reason, qty = decide(e, 85000, 9, now=100.0, opening=False, cfg=_trail_cfg(final_take_mode="full"))
        self.assertEqual(reason, "tp2")
        self.assertEqual(qty, 9)


class MergeScaleInTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "auto_stops.json"
        self._patch = mock.patch("trading.auto_stop._FILE", self.path)
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def test_merge_preserves_stage_and_stop_floor(self) -> None:
        with mock.patch("trading.auto_stop.exit_policy.load_atr_pct", return_value=3.0):
            first = register_stop("005930", "삼성전자", 9, 65000, 70000, "o1", atr_pct=3.0)
        first.stage = 1
        first.high_water = 82000
        first.stop_price = 70210  # 본전 래칫
        first.base_qty = 9
        from trading import auto_stop as az

        with az._lock:
            entries = az._load()
            entries["005930"] = first
            az._save(entries)

        with mock.patch("trading.auto_stop.exit_policy.load_atr_pct", return_value=3.0):
            merged = register_stop(
                "005930", "삼성전자", 3, 66000, 71000, "o2", atr_pct=3.0, merge_scale_in=True
            )
        self.assertEqual(merged.stage, 1)
        self.assertEqual(merged.high_water, 82000)
        self.assertGreaterEqual(merged.stop_price, 70210)  # 래칫 후퇴 금지
        self.assertEqual(merged.base_qty, 9)  # stage>=1 이면 base 유지
        self.assertEqual(merged.qty, 12)
        # stage>=1 이면 decide 가 tp1 을 보지 않음
        # stage=1 이면 tp1 미해당 — 가격을 tp2 미만·손절 위로
        price = min(merged.tp2 - 100, merged.high_water) if merged.tp2 else merged.entry_price + 1000
        price = max(price, merged.stop_price + 100)
        out = decide(merged, price, 12, now=1.0, opening=False, cfg=_trail_cfg())
        self.assertTrue(out is None or out[0] != "tp1")


class DeferRediagnoseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "deferred_sells.json"
        self._patch_file = mock.patch("trading.deferred_sell._FILE", self.path)
        self._patch_file.start()
        self._settings = tempfile.TemporaryDirectory()
        root = Path(self._settings.name)
        src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
        default = root / "settings-default.json"
        settings = root / "settings.json"
        shutil.copy(src, default)
        self._st_patch = mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings)
        self._st_patch.start()
        st.bootstrap_json(settings, json.loads(default.read_text(encoding="utf-8")))

    def tearDown(self) -> None:
        self._patch_file.stop()
        self._st_patch.stop()
        self._tmp.cleanup()
        self._settings.cleanup()

    def _pending(self, code="005930", price=71000) -> PendingSell:
        return PendingSell(code, "삼성전자", 10, 70000, price, 72, "전량", 3, 10, 0, 3, 10)

    def test_drift_invalidates(self) -> None:
        from trading import deferred_sell as ds

        data = json.loads(st.SETTINGS_FILE.read_text(encoding="utf-8"))
        data["auto_sell"]["defer_rediagnose"] = False
        data["auto_sell"]["defer_invalidate_pct"] = 3.0
        st.SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        with mock.patch.object(ds, "_note_signal"):
            ds.save_deferred(source="watch_sell", pending=[self._pending(price=70000)])

        # +5% 갭
        held = [Holding("005930", "삼성전자", 10, 73500, 70000)]
        with (
            mock.patch.object(ds, "_note_signal") as note,
            mock.patch("trading.exit_policy.in_open_guard", return_value=False),
            mock.patch("trading.auto_sell.has_pending", return_value=False),
            mock.patch("trading.auto_sell.fetch_holdings", return_value=held),
            mock.patch("trading.auto_sell.clear_pending"),
            mock.patch("trading.auto_sell.set_pending") as set_pending,
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_blacklist.trade_block_reason", return_value=None),
        ):
            n = ds.activate_deferred_sells("http://host")
        self.assertEqual(n, 0)
        set_pending.assert_not_called()
        self.assertTrue(any("deferred_invalidated" in str(c) for c in note.call_args_list))

    def test_rediagnose_uses_fresh_pending(self) -> None:
        from trading import deferred_sell as ds
        from trading.auto_sell import DiagnosisResult

        with mock.patch.object(ds, "_note_signal"):
            ds.save_deferred(source="watch_sell", pending=[self._pending()])

        held = [Holding("005930", "삼성전자", 10, 71000, 70000)]
        fresh = PendingSell("005930", "삼성전자", 5, 70000, 71000, 80, "비중 축소", 2, 10, 0, 2, 10)
        result = DiagnosisResult(pending=[fresh], timeout_sec=300)

        with (
            mock.patch.object(ds, "_note_signal"),
            mock.patch("trading.exit_policy.in_open_guard", return_value=False),
            mock.patch("trading.auto_sell.has_pending", return_value=False),
            mock.patch("trading.auto_sell.fetch_holdings", return_value=held),
            mock.patch("trading.auto_sell.run_diagnosis", return_value=result) as diag,
            mock.patch("trading.auto_sell.clear_pending"),
            mock.patch("trading.auto_sell.set_pending"),
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_blacklist.trade_block_reason", return_value=None),
        ):
            n = ds.activate_deferred_sells("http://host")
        self.assertEqual(n, 1)
        diag.assert_called_once()
        self.assertEqual(diag.call_args.kwargs.get("codes"), {"005930"})


if __name__ == "__main__":
    unittest.main()
