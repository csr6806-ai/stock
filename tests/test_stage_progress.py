"""utils.stage_progress — auto buy / recmtotal 텔레그램 단계 안내.
python -m pytest tests/test_stage_progress.py -q
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class StageProgressTest(unittest.TestCase):
    def test_format_stage_multiline(self) -> None:
        from utils.stage_progress import format_stage

        msg = format_stage(
            "[recmtotal]",
            "AI CIO 2차 검토 중 (5종목 · advisory)",
            "규칙 총점 상위 종목을 AI가 한 번 더 봅니다.",
            "advisory는 주석만 남깁니다.",
        )
        lines = msg.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("[recmtotal]"))
        self.assertTrue(lines[1].startswith("· "))
        self.assertIn("주석", lines[2])

    def test_stage_reports_elapsed_when_slow(self) -> None:
        from utils.stage_progress import stage

        out: list[str] = []
        with stage(
            out.append,
            "[auto buy]",
            "느린 단계",
            "설명",
            report_elapsed=True,
            slow_sec=0.05,
        ):
            time.sleep(0.08)
        self.assertGreaterEqual(len(out), 2)
        self.assertIn("완료", out[-1])
        self.assertIn("초", out[-1])


if __name__ == "__main__":
    unittest.main()
