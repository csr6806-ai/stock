"""트레일링 JSONL 복기 연동과 데일리 브리핑 요약."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from telegram import daily_reviewer as dr
from trading import trade_review as tr
from trading import trailing_stop as ts


def _row(**kwargs) -> dict:
    base = {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "code": "005930",
        "mfe_pct": 4.0,
        "mae_pct": -1.0,
        "exit_pct": 2.0,
        "giveback_pct": 2.0,
        "capture_ratio": 0.5,
        "regime": "BULL",
    }
    base.update(kwargs)
    return base


class TrailingSummaryTest(unittest.TestCase):
    def test_summary_averages_and_zero_mfe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "exit_outcomes.jsonl"
            rows = [
                _row(mfe_pct=4.0, exit_pct=2.0, giveback_pct=2.0, mae_pct=-1.2),
                _row(code="000660", mfe_pct=0.0, exit_pct=0.0, giveback_pct=0.0, capture_ratio=9.0, regime="SIDEWAYS"),
                "{bad",
            ]
            path.write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) if isinstance(r, dict) else r for r in rows) + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(ts, "_OUTCOME_PATH", path):
                summary = tr.summarize_trailing_outcomes(days=14)
        self.assertEqual(summary["count"], 2)
        self.assertAlmostEqual(summary["avg_mfe_pct"], 2.0)
        self.assertAlmostEqual(summary["avg_giveback_pct"], 1.0)
        self.assertAlmostEqual(summary["avg_capture_ratio"], 0.25)
        self.assertIn("BULL", summary["by_regime"])
        self.assertFalse(summary["sample_ok"])

    def test_missing_and_corrupt_file_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "none.jsonl"
            with mock.patch.object(ts, "_OUTCOME_PATH", missing):
                empty = tr.summarize_trailing_outcomes(days=7)
            self.assertEqual(empty["count"], 0)
            bad = Path(tmp) / "bad.jsonl"
            bad.write_text("not-json\n{\"ts\": \"nope\"}\n", encoding="utf-8")
            with mock.patch.object(ts, "_OUTCOME_PATH", bad):
                still = tr.summarize_trailing_outcomes(days=7)
            self.assertEqual(still["count"], 0)

    def test_format_branches(self) -> None:
        empty = "\n".join(tr.format_trailing_review_block({"count": 0}))
        self.assertIn("누적 데이터 없음", empty)
        short = "\n".join(tr.format_trailing_review_block({"count": 2}, min_samples=5))
        self.assertIn("표본 부족", short)
        self.assertIn("파라미터 조정 보류", short)
        balanced = "\n".join(
            tr.format_trailing_review_block(
                {
                    "count": 6,
                    "avg_mfe_pct": 4.8,
                    "avg_mae_pct": -1.1,
                    "avg_giveback_pct": 1.4,
                    "avg_capture_ratio": 0.69,
                },
                min_samples=5,
            )
        )
        self.assertIn("균형 양호", balanced)
        giveback = "\n".join(
            tr.format_trailing_review_block(
                {"count": 6, "avg_mfe_pct": 5.0, "avg_mae_pct": -1.0, "avg_giveback_pct": 2.4, "avg_capture_ratio": 0.30},
                min_samples=5,
            )
        )
        self.assertIn("수익 반납", giveback)
        early = "\n".join(
            tr.format_trailing_review_block(
                {"count": 6, "avg_mfe_pct": 3.0, "avg_mae_pct": -0.4, "avg_giveback_pct": 0.4, "avg_capture_ratio": 0.80},
                min_samples=5,
            )
        )
        self.assertIn("조기 청산", early)
        for text in (empty, short, balanced, giveback, early):
            self.assertFalse(any(ord(ch) > 0x1F300 for ch in text))


class BriefingFeedbackTest(unittest.TestCase):
    def test_context_includes_compact_summaries(self) -> None:
        context, _evidence = dr.collect_context(7, 7, changelog_days=7, changelog_max=3)
        for key in (
            "trailing_summary",
            "mfe_mae_summary",
            "buy_skip_summary",
            "followup_summary",
            "deferred_sell_summary",
        ):
            self.assertIn(key, context)
        json.dumps(context, ensure_ascii=False)

    def test_context_isolates_loader_errors(self) -> None:
        with mock.patch("trading.trade_review.summarize_trailing_outcomes", side_effect=RuntimeError("boom")):
            context, _evidence = dr.collect_context(3, 3, changelog_days=3, changelog_max=2)
        self.assertEqual(context["trailing_summary"], {})
        self.assertIn("followup_summary", context)

    def test_briefing_uses_followup_days(self) -> None:
        data = {
            "review_topic": "t",
            "developer": "d",
            "trader": "tr",
            "ai_expert": "a",
            "improve_type": "구조 개선",
            "improve_target": "x",
            "improve_problem": "p",
            "improve_solution": "s",
            "dev_prompt": "prompt",
        }
        with (
            mock.patch("utils.settings.get_trade_review_settings", return_value={"briefing_followup_days": 3, "trailing_review_days": 14, "min_review_samples": 5}),
            mock.patch("trading.trade_review.format_deferred_sell_review_block", return_value=["defer"]) as defer,
            mock.patch("trading.trade_review.format_followup_review_block", return_value=["follow"]) as follow,
            mock.patch("trading.trade_review.summarize_trailing_outcomes", return_value={"count": 0}),
        ):
            dr.format_briefing(dr.Briefing(data, model="m"))
        defer.assert_called_once_with(days=3)
        follow.assert_called_once_with(days=3)
        source = Path(dr.__file__).read_text(encoding="utf-8")
        self.assertNotIn("format_deferred_sell_review_block(days=1)", source)
        self.assertNotIn("format_followup_review_block(days=1)", source)


if __name__ == "__main__":
    unittest.main()
