"""이탈 확인 히스테리시스 · 트레일링 MFE/MAE 복기 로그."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from trading import auto_stop as ast
from trading import exit_policy as ep
from trading import trailing_stop as trst


class StepBreachTimerTest(unittest.TestCase):
    def test_weak_rebound_keeps_breach_timer(self) -> None:
        floor = 10000.0
        # 59초 이탈 후 약한 반등 +0.2% (< 0.4%), 3초
        triggered, breach, recover, holds = ep.step_breach_timer(
            price=10020.0,
            floor_price=floor,
            now=162.0,
            breach_at=100.0,
            recover_at=0.0,
            confirm_sec=60,
            hysteresis_pct=0.4,
            recover_grace_sec=8,
            hysteresis_holds=0,
        )
        self.assertFalse(triggered)
        self.assertEqual(breach, 100.0)
        self.assertEqual(recover, 162.0)
        self.assertEqual(holds, 1)

        triggered, breach, recover, holds = ep.step_breach_timer(
            price=10020.0,
            floor_price=floor,
            now=165.0,
            breach_at=breach,
            recover_at=recover,
            confirm_sec=60,
            hysteresis_pct=0.4,
            recover_grace_sec=8,
            hysteresis_holds=holds,
        )
        self.assertFalse(triggered)
        self.assertEqual(breach, 100.0)
        self.assertEqual(holds, 2)

    def test_rebreach_uses_original_timer(self) -> None:
        triggered, breach, recover, holds = ep.step_breach_timer(
            price=9990.0,
            floor_price=10000.0,
            now=160.0,
            breach_at=100.0,
            recover_at=159.0,
            confirm_sec=60,
            hysteresis_pct=0.4,
            recover_grace_sec=8,
            hysteresis_holds=1,
        )
        self.assertTrue(triggered)
        self.assertEqual(breach, 100.0)
        self.assertEqual(recover, 0.0)

    def test_strong_rebound_resets(self) -> None:
        triggered, breach, recover, holds = ep.step_breach_timer(
            price=10040.0,
            floor_price=10000.0,
            now=150.0,
            breach_at=100.0,
            recover_at=140.0,
            confirm_sec=60,
            hysteresis_pct=0.4,
            recover_grace_sec=8,
            hysteresis_holds=3,
        )
        self.assertFalse(triggered)
        self.assertEqual((breach, recover, holds), (0.0, 0.0, 0))

    def test_weak_rebound_grace_resets(self) -> None:
        triggered, breach, recover, holds = ep.step_breach_timer(
            price=10020.0,
            floor_price=10000.0,
            now=170.0,
            breach_at=100.0,
            recover_at=160.0,
            confirm_sec=60,
            hysteresis_pct=0.4,
            recover_grace_sec=8,
            hysteresis_holds=2,
        )
        self.assertFalse(triggered)
        self.assertEqual((breach, recover, holds), (0.0, 0.0, 0))

    def test_open_guard_resets(self) -> None:
        out = ep.step_breach_timer(
            price=9900.0,
            floor_price=10000.0,
            now=120.0,
            breach_at=100.0,
            recover_at=0.0,
            confirm_sec=60,
            in_open_guard=True,
            hysteresis_holds=2,
        )
        self.assertEqual(out, (False, 0.0, 0.0, 0))

    def test_legacy_zero_hysteresis_resets_immediately(self) -> None:
        out = ep.step_breach_timer(
            price=10001.0,
            floor_price=10000.0,
            now=150.0,
            breach_at=100.0,
            recover_at=0.0,
            confirm_sec=60,
            hysteresis_pct=0.0,
            recover_grace_sec=0.0,
            hysteresis_holds=4,
        )
        self.assertEqual(out, (False, 0.0, 0.0, 0))

    def test_invalid_prices_are_safe(self) -> None:
        out = ep.step_breach_timer(
            price=0.0,
            floor_price=10000.0,
            now=10.0,
            breach_at=1.0,
            recover_at=0.0,
            confirm_sec=60,
        )
        self.assertEqual(out[0], False)


class TrailingMetricsAndLogTest(unittest.TestCase):
    def test_metrics_and_zero_mfe_guard(self) -> None:
        m = trst._exit_metrics(60000, 63200, 65400, 59400)
        self.assertEqual(m["mfe_pct"], 9.0)
        self.assertEqual(m["mae_pct"], -1.0)
        self.assertEqual(m["exit_pct"], 5.33)
        self.assertEqual(m["giveback_pct"], 3.67)
        self.assertEqual(m["capture_ratio"], 0.5922)
        flat = trst._exit_metrics(60000, 60000, 60000, 60000)
        self.assertEqual(flat["mfe_pct"], 0.0)
        self.assertEqual(flat["capture_ratio"], 0.0)

    def test_summarize_skips_corrupt_lines(self) -> None:
        now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "exit_outcomes.jsonl"
            rows = [
                {
                    "ts": now,
                    "reason": "trail",
                    "mfe_pct": 8.0,
                    "exit_pct": 5.0,
                    "giveback_pct": 3.0,
                    "capture_ratio": 0.625,
                    "mae_pct": -1.0,
                    "hysteresis_holds": 2,
                },
                {
                    "ts": now,
                    "reason": "breakeven",
                    "mfe_pct": 5.0,
                    "exit_pct": 0.4,
                    "giveback_pct": 4.6,
                    "capture_ratio": 0.08,
                    "mae_pct": -0.5,
                    "hysteresis_holds": 0,
                },
            ]
            path.write_text(
                json.dumps(rows[0], ensure_ascii=False)
                + "\n{not-json\n"
                + json.dumps(rows[1], ensure_ascii=False)
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(trst, "_OUTCOME_PATH", path):
                summary = trst.summarize_trailing_outcomes(days=7)
                report = trst.format_trailing_outcomes_report(days=7)
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["by_reason"]["trail"]["count"], 1)
        self.assertEqual(summary["by_reason"]["breakeven"]["count"], 1)
        self.assertEqual(summary["hysteresis_used_count"], 1)
        self.assertNotRegex(report, r"[\U0001F300-\U0001FAFF]")
        self.assertIn("[트레일링 복기 집계]", report)

    def test_restore_preserves_hysteresis_fields(self) -> None:
        pos = trst._Position(
            stk_cd="005930",
            stk_nm="삼성전자",
            qty=10,
            avg_prc=10000,
            low_water=9900,
            recover_at=123.0,
            hysteresis_holds=3,
            in_flight=True,
        )
        trst._positions["005930"] = pos
        trst._restore_after_sell_fail("005930", 5)
        restored = trst._positions["005930"]
        self.assertEqual(restored.low_water, 9900)
        self.assertEqual(restored.recover_at, 123.0)
        self.assertEqual(restored.hysteresis_holds, 3)
        trst._positions.clear()

    def test_exit_notice_has_no_emoji(self) -> None:
        metrics = trst._exit_metrics(60000, 63200, 65400, 59400)
        text = trst.format_trailing_exit_notice(
            stk_nm="삼성전자",
            stk_cd="005930",
            reason="trail",
            qty=10,
            exit_price=63200,
            peak_price=65400,
            low_water=59400,
            metrics=metrics,
            breach_elapsed_sec=60.4,
            hysteresis_holds=3,
            ord_no="1",
            reason_text="고점 대비 하락 트레일",
        )
        self.assertIn("MFE 포획률: 59.2%", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


class AutoStopHysteresisCompatTest(unittest.TestCase):
    def test_legacy_json_loads_without_new_fields(self) -> None:
        raw = {
            "stk_cd": "005930",
            "stk_nm": "삼성전자",
            "qty": 3,
            "stop_price": 95000,
            "entry_price": 100000,
            "ord_no": "1",
            "registered_at": "2026-12-23",
        }
        entry = ast.StopEntry(**{k: v for k, v in raw.items() if k in ast._FIELD_NAMES})
        self.assertEqual(entry.recover_at, 0.0)
        self.assertEqual(entry.hysteresis_holds, 0)

    def test_decide_holds_timer_on_weak_rebound(self) -> None:
        entry = ast.StopEntry(
            stk_cd="005930",
            stk_nm="삼성전자",
            qty=3,
            stop_price=95000,
            entry_price=100000,
            ord_no="1",
            registered_at="2026-12-23",
            hard_floor=90000,
            tp1=103000,
            tp2=120000,
            status=ast.STATUS_HELD,
        )
        cfg = {
            "confirm_sec": 60,
            "tp_confirm_sec": 0,
            "recover_hysteresis_pct": 0.4,
            "recover_grace_sec": 8,
            "pre_tp1_protect_enabled": False,
        }
        self.assertIsNone(ast.decide(entry, 94900, 3, now=100.0, opening=False, cfg=cfg))
        self.assertEqual(entry.breach_at, 100.0)
        # +0.2% 약한 반등
        weak = int(95000 * 1.002)
        self.assertIsNone(ast.decide(entry, weak, 3, now=150.0, opening=False, cfg=cfg))
        self.assertEqual(entry.breach_at, 100.0)
        self.assertGreaterEqual(entry.hysteresis_holds, 1)
        out = ast.decide(entry, 94900, 3, now=161.0, opening=False, cfg=cfg)
        self.assertEqual(out, ("stop", 3))


if __name__ == "__main__":
    unittest.main()
