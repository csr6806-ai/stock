"""텔레그램 드라이브적용 — 미적용 판정·날짜순·명령. python -m unittest tests.test_drive_apply_cmd"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telegram.commands.drive_apply_cmd import handle_drive_apply
from telegram.commands.help_cmd import handle_help
from utils.drive_prompt_apply import classify, extract_summary, pending_sorted, sort_key


_PENDING = """### 검토 요약
- **선정 배경**: 테스트용 미적용 배경 문장입니다. 기존 코드에 없는 고유 문구 ABCXYZ.
- **기대 개선 효과**: 테스트용 미적용 효과 문장입니다. 고유 효과 DEFUVW.
- **핵심 수정 대상**: `tests/test_drive_apply_missing_unique.py`
"""

_APPLIED = """### 검토 요약
- **선정 배경**: 이미 있는 테스트 파일로 적용 여부를 가리는 배경입니다.
- **기대 개선 효과**: 관련 테스트가 있으면 적용됨으로 봅니다.
- **핵심 수정 대상**: `tests/test_drive_apply_cmd.py`
"""

_SKIP = """# Oracle 배포
본문에 선정 배경이 없습니다.
"""


class DrivePromptClassifyTest(unittest.TestCase):
    def test_extract_summary(self) -> None:
        bg, ef = extract_summary(_PENDING)
        self.assertIn("ABCXYZ", bg)
        self.assertIn("DEFUVW", ef)

    def test_pending_when_test_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            info = classify("20261219_2247_sample.md", _PENDING, root=Path(tmp))
        self.assertEqual(info["status"], "pending")

    def test_applied_when_named_test_exists(self) -> None:
        info = classify("20261218_0100_sample.md", _APPLIED)
        self.assertEqual(info["status"], "applied")

    def test_skip_without_summary(self) -> None:
        info = classify("20261213_2021_oracle.md", _SKIP)
        self.assertEqual(info["status"], "skipped")

    def test_skip_apple_shop_leftover(self) -> None:
        info = classify(
            "20261216_1006_apple_shop_supabase_vercel_dashboard.md",
            _PENDING,
        )
        self.assertEqual(info["status"], "skipped")

    def test_pending_sorted_by_filename_date(self) -> None:
        rows = [
            {"name": "20261219_2247_b.md", "status": "pending"},
            {"name": "20261218_0100_a.md", "status": "applied"},
            {"name": "20261217_0900_c.md", "status": "pending"},
        ]
        names = [r["name"] for r in pending_sorted(rows)]
        self.assertEqual(names, ["20261217_0900_c.md", "20261219_2247_b.md"])
        self.assertLess(sort_key("20261217_0900_c.md"), sort_key("20261219_2247_b.md"))


class DriveApplyCommandTest(unittest.TestCase):
    def test_help_lists_command(self) -> None:
        out = handle_help([])
        self.assertIn("드라이브적용", out)
        topic = handle_help(["드라이브적용"])
        self.assertIn("드라이브적용", topic)

    def test_status_without_run(self) -> None:
        with mock.patch("telegram.commands.drive_apply_cmd.format_status", return_value="[드라이브적용 상태]"):
            out = handle_drive_apply("드라이브적용 status")
        self.assertIn("드라이브적용", out)

    def test_list_requires_credentials(self) -> None:
        with mock.patch("telegram.commands.drive_apply_cmd.google_drive.credentials_ready", return_value=False):
            out = handle_drive_apply("드라이브적용 list")
        self.assertIn("Drive 인증", out)

    def test_start_requires_credentials(self) -> None:
        with mock.patch("telegram.commands.drive_apply_cmd.google_drive.credentials_ready", return_value=False):
            out = handle_drive_apply("드라이브적용")
        self.assertIn("Drive 인증", out)

    def test_list_formats_scan(self) -> None:
        rows = [
            {
                "name": "20261217_0900_old.md",
                "status": "applied",
                "reason": "관련 테스트 있음",
            },
            {
                "name": "20261219_2247_new.md",
                "status": "pending",
                "reason": "미적용",
            },
        ]
        with (
            mock.patch("telegram.commands.drive_apply_cmd.google_drive.credentials_ready", return_value=True),
            mock.patch("telegram.commands.drive_apply_cmd.scan_drive", return_value=rows),
        ):
            out = handle_drive_apply("드라이브적용 list")
        self.assertIn("미적용 1건", out)
        self.assertIn("20261219_2247_new.md", out)
        self.assertLess(out.index("20261217_0900_old.md"), out.index("20261219_2247_new.md"))


if __name__ == "__main__":
    unittest.main()
