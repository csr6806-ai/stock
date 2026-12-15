"""Oracle 배포 텔레그램 본문 포맷 검증.
python -m unittest tests.test_cloud_deploy_notify
"""

from __future__ import annotations

import unittest

from utils.cloud_deploy_notify import format_deploy_rollback, format_deploy_success


class CloudDeployNotifyFormatTest(unittest.TestCase):
    def test_success_includes_summary(self) -> None:
        text = format_deploy_success(
            short="8b2a8ae",
            prev_short="832d3bb",
            subjects=[
                "Merge pull request #4 from csr6806-ai/cursor/unfilled-market-sell-fix-2ca4",
                "Fix stuck market sells with SOR and aggressive followup",
            ],
            paths=[
                "trading/sell_followup.py",
                "api/kt10001.py",
                "utils/order_session.py",
                "telegram/exit_scheduler.py",
            ],
            pip_ran=False,
            tests_ran=True,
        )
        self.assertIn("클라우드 배포 완료", text)
        self.assertIn("* 배포: 예", text)
        self.assertIn("8b2a8ae", text)
        self.assertIn("832d3bb", text)
        self.assertIn("Fix stuck market sells", text)
        self.assertIn("trading(", text)
        self.assertIn("파일 수: 4", text)
        self.assertIn("pytest", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001F9FF]")

    def test_rollback_includes_reason(self) -> None:
        text = format_deploy_rollback(
            reason="pytest failed",
            restored="832d3bb",
            attempted_short="deadbeef",
            subjects=["bad change"],
        )
        self.assertIn("클라우드 배포 롤백", text)
        self.assertIn("배포: 실패 후 롤백", text)
        self.assertIn("pytest failed", text)
        self.assertIn("deadbeef", text)
        self.assertIn("bad change", text)


class CloudUpdateScriptNotifyTest(unittest.TestCase):
    def test_script_uses_formatter(self) -> None:
        from pathlib import Path

        text = (Path(__file__).resolve().parents[1] / "scripts" / "cloud_update.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("cloud_deploy_notify", text)
        self.assertIn("notify_py success", text)
        self.assertIn("no Telegram (skip spam)", text)
        self.assertIn("DEPLOY_NOTIFY_SUBJECTS", text)


if __name__ == "__main__":
    unittest.main()
