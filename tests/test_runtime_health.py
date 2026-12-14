"""런타임 진단·ops 이벤트 · 브리핑 자동 수정.  python -m unittest tests.test_runtime_health"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telegram import daily_reviewer as dr
from utils import ops_events, runtime_health


class OpsEventsTest(unittest.TestCase):
    def test_record_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            with mock.patch.object(ops_events, "EVENTS_PATH", path):
                ops_events.record_ops_event("autobuy", "float() NAType")
                ops_events.record_ops_event("watch", "timeout", level="warn")
                rows = ops_events.load_ops_events(days=7)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["source"], "autobuy")
            self.assertIn("NAType", rows[0]["message"])


class RuntimeHealthTest(unittest.TestCase):
    def test_collect_ok_without_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            with (
                mock.patch.object(ops_events, "EVENTS_PATH", path),
                mock.patch.object(runtime_health, "_recent_implement_failures", return_value=[]),
            ):
                h = runtime_health.collect_runtime_health(days=3)
            self.assertIn(h["severity"], ("ok", "warn", "high", "critical"))
            self.assertIn("summary", h)
            self.assertFalse(h["needs_fix"] and h["ops_error_count"] == 0 and not h["compile_errors"])

    def test_needs_fix_when_ops_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            with mock.patch.object(ops_events, "EVENTS_PATH", path):
                ops_events.record_ops_event("autobuy", "boom")
                with mock.patch.object(runtime_health, "_recent_implement_failures", return_value=[]):
                    with mock.patch.object(runtime_health, "_py_compile_smoke", return_value=[]):
                        h = runtime_health.collect_runtime_health(days=3)
            self.assertTrue(h["needs_fix"])
            self.assertGreaterEqual(h["ops_error_count"], 1)


class AutoFixGateTest(unittest.TestCase):
    def test_should_auto_fix_bug(self) -> None:
        b = dr.Briefing(
            {
                "review_topic": "t",
                "developer": "d",
                "trader": "t",
                "ai_expert": "a",
                "improve_type": "버그",
                "improve_target": "x",
                "improve_problem": "p",
                "improve_solution": "s",
                "dev_prompt": "fix it",
            }
        )
        self.assertTrue(dr.should_auto_fix(b, {"auto_fix": True}))
        self.assertFalse(dr.should_auto_fix(b, {"auto_fix": False}))

    def test_should_auto_fix_health(self) -> None:
        data = {
            "review_topic": "t",
            "developer": "d",
            "trader": "t",
            "ai_expert": "a",
            "improve_type": "공통화",
            "improve_target": "x",
            "improve_problem": "p",
            "improve_solution": "s",
            "dev_prompt": "prompt",
        }
        b = dr.Briefing(data)
        self.assertTrue(dr.should_auto_fix(b, {"auto_fix": True}, {"needs_fix": True}))
        self.assertFalse(dr.should_auto_fix(b, {"auto_fix": True}, {"needs_fix": False}))

    def test_maybe_auto_fix_starts_thread(self) -> None:
        data = {
            "review_topic": "t",
            "developer": "d",
            "trader": "t",
            "ai_expert": "a",
            "improve_type": "버그",
            "improve_target": "trading/auto_buy.py",
            "improve_problem": "NAType",
            "improve_solution": "to_float",
            "dev_prompt": "harden float",
        }
        b = dr.Briefing(data, evidence="e")
        with (
            mock.patch("utils.settings.get_daily_briefing", return_value={"auto_fix": True}),
            mock.patch("utils.settings.get_elevate_cycle", return_value={"max_files": 4}),
            mock.patch("utils.elevate_state.load_state", return_value={"running": False, "pending": None}),
            mock.patch("utils.elevate_state.get_pending", return_value=None),
            mock.patch("utils.elevate_state.set_pending", return_value={"id": "1", "expert": {}}) as set_p,
            mock.patch("utils.elevate_history.record_proposal"),
            mock.patch("telegram.elevate_implementer.start_implementation_thread", return_value=True) as start,
        ):
            note = dr.maybe_auto_fix_from_briefing(b, health={"needs_fix": True, "severity": "high"})
        self.assertIn("자동 적용", note)
        set_p.assert_called_once()
        start.assert_called_once()


class ContextHealthTest(unittest.TestCase):
    def test_context_includes_runtime_health(self) -> None:
        context, evidence = dr.collect_context(7, 7, changelog_days=7, changelog_max=5)
        self.assertIn("runtime_health", context)
        self.assertIn("severity", context["runtime_health"])
        self.assertIn("진단", evidence)


if __name__ == "__main__":
    unittest.main()
