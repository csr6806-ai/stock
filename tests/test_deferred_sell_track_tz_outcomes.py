"""유예매도 트랙 보존·타임존·outcome 확정 기록.  python -m unittest tests.test_deferred_sell_track_tz_outcomes"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from trading.auto_sell import Holding, PendingSell
from trading import deferred_sell as ds
from trading.deferred_sell import _asymmetric_bounds, _to_epoch, evaluate_deferred_item
from utils import settings as st

_KST = ZoneInfo("Asia/Seoul")


class EpochAndBoundsTest(unittest.TestCase):
    def test_z_and_kst_same_instant(self) -> None:
        z = _to_epoch("2026-12-25T01:00:00Z")
        kst = _to_epoch("2026-12-25T10:00:00+09:00")
        self.assertIsNotNone(z)
        self.assertAlmostEqual(z, kst, places=3)

    def test_naive_iso_is_kst(self) -> None:
        naive = _to_epoch("2026-12-25T10:00:00")
        aware = datetime(2026, 12, 25, 10, 0, 0, tzinfo=_KST).timestamp()
        self.assertAlmostEqual(naive, aware, places=3)

    def test_zero_legacy_falls_back(self) -> None:
        up, down = _asymmetric_bounds({"defer_invalidate_pct": 0})
        self.assertEqual(up, 2.5)
        self.assertEqual(down, -2.0)

    def test_zero_up_key_falls_back(self) -> None:
        up, down = _asymmetric_bounds(
            {"defer_invalidate_up_pct": 0, "defer_invalidate_down_pct": 0}
        )
        self.assertEqual(up, 2.5)
        self.assertEqual(down, -2.0)

    def test_fresh_down_escalates_when_soft_off(self) -> None:
        now = datetime(2026, 12, 25, 10, 0, 0)
        ev = evaluate_deferred_item(
            plan_ref_price=10000,
            current_price=9700,
            queued_ts=now - timedelta(seconds=20),
            reason="trailing",
            now_ts=now,
            cfg={
                "execute_freshness_sec": 180,
                "defer_invalidate_up_pct": 2.5,
                "defer_invalidate_down_pct": -2.0,
                "soft_exit_escalate_enabled": False,
                "defer_fresh_down_escalate": True,
            },
        )
        self.assertEqual(ev.action, "ESCALATE_SELL")


class ActivateOutcomeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "deferred_sells.json"
        self._patch_file = mock.patch("trading.deferred_sell._FILE", self.path)
        self._patch_file.start()
        self.outcome = Path(self._tmp.name) / "outcomes.jsonl"
        self._patch_out = mock.patch("trading.deferred_sell._OUTCOME_PATH", self.outcome)
        self._patch_out.start()
        self._settings = tempfile.TemporaryDirectory()
        root = Path(self._settings.name)
        src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
        default = root / "settings-default.json"
        settings = root / "settings.json"
        shutil.copy(src, default)
        self._st_patch = mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings)
        self._st_patch.start()
        st.bootstrap_json(settings, json.loads(default.read_text(encoding="utf-8")))
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["auto_sell"]["defer_rediagnose"] = True
        data["auto_sell"]["defer_respect_open_guard"] = False
        settings.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def tearDown(self) -> None:
        self._patch_file.stop()
        self._patch_out.stop()
        self._st_patch.stop()
        self._tmp.cleanup()
        self._settings.cleanup()

    def _save(self, pending: PendingSell) -> None:
        with mock.patch.object(ds, "_note_signal"):
            ds.save_deferred(source="auto_sell", pending=[pending])

    def _outcomes(self) -> list[dict]:
        if not self.outcome.exists():
            return []
        rows = []
        for line in self.outcome.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows

    def test_risk_rebound_below_breakeven_is_not_invalidated(self) -> None:
        pending = PendingSell("005930", "삼성전자", 10, 70000, 68000, 80, "위험 손절", 3, 10)
        self._save(pending)
        held = [Holding("005930", "삼성전자", 10, 69800, 70000)]  # +2.6% 이지만 평단 아래
        diag_pending = [PendingSell("005930", "삼성전자", 10, 70000, 69800, 80, "위험 손절", 3, 10)]

        class _Diag:
            pending = diag_pending
            timeout_sec = 300

        with (
            mock.patch.object(ds, "_note_signal"),
            mock.patch("trading.exit_policy.in_open_guard", return_value=False),
            mock.patch("trading.auto_sell.has_pending", return_value=False),
            mock.patch("trading.auto_sell.fetch_holdings", return_value=held),
            mock.patch("trading.auto_sell.run_diagnosis", return_value=_Diag()),
            mock.patch("trading.auto_sell.clear_pending"),
            mock.patch("trading.auto_sell.set_pending"),
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_blacklist.trade_block_reason", return_value=None),
        ):
            # created_at 을 신선 구간으로 맞추기 위해 파일의 created_at 을 덮는다
            data = json.loads(self.path.read_text(encoding="utf-8"))
            data["items"][0]["created_at"] = datetime.now().isoformat(timespec="seconds")
            self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            n = ds.activate_deferred_sells("http://host")

        self.assertEqual(n, 1)
        statuses = [row["status"] for row in self._outcomes()]
        self.assertNotIn("invalidated_rebound", statuses)
        self.assertIn("executed", statuses)

    def test_rediagnose_failure_does_not_record_executed(self) -> None:
        pending = PendingSell("005930", "삼성전자", 10, 70000, 70000, 80, "위험 손절", 3, 10)
        self._save(pending)
        held = [Holding("005930", "삼성전자", 10, 70000, 70000)]
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["items"][0]["created_at"] = datetime.now().isoformat(timespec="seconds")
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        with (
            mock.patch.object(ds, "_note_signal"),
            mock.patch("trading.exit_policy.in_open_guard", return_value=False),
            mock.patch("trading.auto_sell.has_pending", return_value=False),
            mock.patch("trading.auto_sell.fetch_holdings", return_value=held),
            mock.patch("trading.auto_sell.run_diagnosis", side_effect=RuntimeError("boom")),
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_blacklist.trade_block_reason", return_value=None),
        ):
            n = ds.activate_deferred_sells("http://host")

        self.assertEqual(n, 0)
        statuses = [row["status"] for row in self._outcomes()]
        self.assertNotIn("executed", statuses)
        self.assertIn("rediagnose_failed", statuses)

    def test_stale_rebalance_records_hold_cancel(self) -> None:
        pending = PendingSell("005930", "삼성전자", 10, 70000, 70000, 80, "리밸런스", 3, 10)
        pending.kind = "rebalance"
        self._save(pending)
        held = [Holding("005930", "삼성전자", 10, 70050, 70000)]
        old = (datetime.now() - timedelta(seconds=400)).isoformat(timespec="seconds")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["items"][0]["created_at"] = old
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        with (
            mock.patch.object(ds, "_note_signal"),
            mock.patch("trading.exit_policy.in_open_guard", return_value=False),
            mock.patch("trading.auto_sell.has_pending", return_value=False),
            mock.patch("trading.auto_sell.fetch_holdings", return_value=held),
            mock.patch("trading.auto_sell.run_diagnosis", return_value=mock.Mock(pending=[], timeout_sec=300)),
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_blacklist.trade_block_reason", return_value=None),
        ):
            ds.activate_deferred_sells("http://host")

        statuses = [row["status"] for row in self._outcomes()]
        self.assertIn("hold_cancel", statuses)
        self.assertNotIn("invalidated_rebound", statuses)


if __name__ == "__main__":
    unittest.main()
