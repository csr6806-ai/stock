"""유예 매도 예외 복원·사후 복기 집계.  python -m unittest tests.test_deferred_sell_outcomes"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from trading.auto_sell import Holding, PendingSell
from trading import deferred_sell as ds
from utils import settings as st

_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF]")


class RestoreOnDiagnosisErrorTest(unittest.TestCase):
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
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["auto_sell"]["defer_rediagnose"] = True
        data["auto_sell"]["defer_respect_open_guard"] = False
        settings.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def tearDown(self) -> None:
        self._patch_file.stop()
        self._st_patch.stop()
        self._tmp.cleanup()
        self._settings.cleanup()

    def _save(self, code: str, name: str) -> None:
        pending = PendingSell(code, name, 10, 70000, 70000, 80, "위험 손절", 3, 10)
        with mock.patch.object(ds, "_note_signal"):
            ds.save_deferred(source="auto_sell", pending=[pending])

    def _activate_with_error(self, exc: BaseException) -> int:
        held = [Holding("005930", "삼성전자", 10, 70000, 70000)]
        with (
            mock.patch.object(ds, "_note_signal"),
            mock.patch("trading.exit_policy.in_open_guard", return_value=False),
            mock.patch("trading.auto_sell.has_pending", return_value=False),
            mock.patch("trading.auto_sell.fetch_holdings", return_value=held),
            mock.patch("trading.auto_sell.run_diagnosis", side_effect=exc),
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_blacklist.trade_block_reason", return_value=None),
        ):
            return ds.activate_deferred_sells("http://host")

    def test_timeout_restores_candidates(self) -> None:
        self._save("005930", "삼성전자")
        n = self._activate_with_error(TimeoutError("rediagnose timeout"))
        self.assertEqual(n, 0)
        codes = [
            str(order.get("code"))
            for item in ds.list_deferred()
            for order in (item.get("orders") or [])
        ]
        self.assertIn("005930", codes)

    def test_runtime_error_restores_candidates(self) -> None:
        self._save("005930", "삼성전자")
        n = self._activate_with_error(RuntimeError("unexpected"))
        self.assertEqual(n, 0)
        codes = [
            str(order.get("code"))
            for item in ds.list_deferred()
            for order in (item.get("orders") or [])
        ]
        self.assertIn("005930", codes)

    def test_restore_merges_without_dropping_new_item(self) -> None:
        self._save("000660", "SK하이닉스")
        lost = {
            "id": "lost1",
            "orders": [{"code": "005930", "name": "삼성전자", "qty": 1}],
        }
        ds._restore_candidates([(lost, [])])
        codes = [
            str(order.get("code"))
            for item in ds.list_deferred()
            for order in (item.get("orders") or [])
        ]
        self.assertIn("000660", codes)
        self.assertIn("005930", codes)


class LoadAndSummarizeTest(unittest.TestCase):
    def test_load_skips_corrupt_and_filters_days(self) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        old = (datetime.now() - timedelta(days=20)).strftime("%Y-%m-%d")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.jsonl"
            path.write_text(
                "\n".join(
                    [
                        "",
                        "{bad",
                        "[]",
                        json.dumps({"date": today, "status": "executed", "code": "005930"}),
                        json.dumps({"date": old, "status": "executed", "code": "000660"}),
                        json.dumps({"date": "not-a-date", "status": "executed", "code": "035420"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rows = ds.load_defer_outcomes(days=7, path=path, max_items=200)
        codes = [r.get("code") for r in rows]
        self.assertEqual(codes, ["005930"])

    def test_load_missing_file_returns_empty(self) -> None:
        rows = ds.load_defer_outcomes(path=Path("/tmp/deferred-missing-outcomes.jsonl"))
        self.assertEqual(rows, [])

    def test_summarize_ignores_bad_numbers_and_emits_hints(self) -> None:
        records = [
            {"action": "ESCALATE_SELL", "reason": "hard_stop", "drift_pct": None, "age_sec": "bad"},
            {"action": "ESCALATE_SELL", "reason": "hard_stop", "drift_pct": float("nan"), "age_sec": 10},
            {"action": "ESCALATE_SELL", "reason": "soft_exit_escalate", "drift_pct": -2.8, "age_sec": 20},
            {"action": "EXECUTE_SELL", "reason": "take_profit", "drift_pct": 0.2, "age_sec": 30},
            {"action": "EXECUTE_SELL", "reason": "take_profit", "drift_pct": 0.1, "age_sec": 40},
        ]
        summary = ds.summarize_defer_outcomes(records, days=14)
        self.assertEqual(summary["total"], 5)
        self.assertEqual(summary["by_action"]["ESCALATE_SELL"]["count"], 3)
        self.assertAlmostEqual(summary["by_action"]["ESCALATE_SELL"]["avg_drift_pct"], -2.8)
        self.assertTrue(any("에스컬레이션 비율 높음" in h for h in summary["hints"]))

        rebound = [
            {"action": "INVALIDATE_REBOUND", "reason": "trailing", "drift_pct": 3.0, "age_sec": 10, "stale": True},
            {"action": "INVALIDATE_REBOUND", "reason": "trailing", "drift_pct": 2.6, "age_sec": 12, "stale": True},
            {"action": "EXECUTE_SELL", "reason": "take_profit", "drift_pct": 0.1, "age_sec": 8},
            {"action": "EXECUTE_SELL", "reason": "take_profit", "drift_pct": 0.2, "age_sec": 9},
            {"action": "HOLD_CANCEL", "reason": "rebalance", "drift_pct": 0.0, "age_sec": 11},
        ]
        rebound_sum = ds.summarize_defer_outcomes(rebound, days=14)
        self.assertTrue(any("반등 무효화 비율 높음" in h for h in rebound_sum["hints"]))
        self.assertTrue(any("신선도 만료 비율 높음" in h for h in rebound_sum["hints"]))

        balanced = [
            {"action": "EXECUTE_SELL", "reason": "take_profit", "drift_pct": 0.3, "age_sec": 20},
            {"action": "EXECUTE_SELL", "reason": "take_profit", "drift_pct": 0.1, "age_sec": 22},
            {"action": "EXECUTE_SELL", "reason": "trailing", "drift_pct": -0.2, "age_sec": 18},
            {"action": "ESCALATE_SELL", "reason": "hard_stop", "drift_pct": -2.1, "age_sec": 40},
            {"action": "INVALIDATE_REBOUND", "reason": "trailing", "drift_pct": 2.7, "age_sec": 50},
        ]
        ok = ds.summarize_defer_outcomes(balanced, days=14)
        self.assertEqual(ok["hints"], ["유예 매도 임계치 균형 양호"])

        empty = ds.summarize_defer_outcomes([], days=14)
        self.assertEqual(empty["total"], 0)
        self.assertEqual(empty["by_action"], {})
        self.assertEqual(empty["hints"], [])

    def test_report_format_empty_and_no_emoji(self) -> None:
        empty = ds.format_defer_outcomes_report(ds.summarize_defer_outcomes([], days=14))
        self.assertIn("[1] 유예 매도 사후 복기 요약", empty)
        self.assertIn("====================", empty)
        self.assertIn("* 전체 집계:", empty)
        self.assertIn("> 진단:", empty)
        self.assertIsNone(_EMOJI.search(empty))

        records = [
            {"action": "EXECUTE_SELL", "reason": "take_profit", "drift_pct": 0.35, "age_sec": 85},
            {"action": "ESCALATE_SELL", "reason": "hard_stop", "drift_pct": -2.74, "age_sec": 142},
            {"action": "INVALIDATE_REBOUND", "reason": "trailing", "drift_pct": 3.12, "age_sec": 190},
            {"action": "HOLD_CANCEL", "reason": "rebalance", "drift_pct": 0.10, "age_sec": 210},
            {"action": "RECHECK_REQUIRED", "reason": "trailing", "drift_pct": -0.40, "age_sec": 240},
        ]
        text = ds.format_defer_outcomes_report(ds.summarize_defer_outcomes(records, days=14))
        self.assertIn("- EXECUTE_SELL:", text)
        self.assertIn("* 사유별 분포:", text)
        self.assertIsNone(_EMOJI.search(text))


if __name__ == "__main__":
    unittest.main()
