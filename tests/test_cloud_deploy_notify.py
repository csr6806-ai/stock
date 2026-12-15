"""Oracle 배포 텔레그램 본문 포맷·실패 로그 검증.
python -m unittest tests.test_cloud_deploy_notify
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from utils import cloud_deploy_notify as cdn
from utils.cloud_deploy_notify import format_deploy_rollback, format_deploy_success


class CloudDeployNotifyFormatTest(unittest.TestCase):
    def test_success_includes_summary_and_restart(self) -> None:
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
            restart_ok=True,
            restart_detail="active · systemctl restart 완료",
        )
        self.assertIn("클라우드 배포 완료", text)
        self.assertIn("* 배포: 예", text)
        self.assertIn("* 재기동: 예", text)
        self.assertIn("active · systemctl restart 완료", text)
        self.assertIn("8b2a8ae", text)
        self.assertIn("Fix stuck market sells", text)
        self.assertIn("파일 수: 4", text)
        self.assertIn("pytest", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001F9FF]")

    def test_success_restart_fail_line(self) -> None:
        text = format_deploy_success(
            short="abc",
            prev_short="def",
            subjects=[],
            paths=[],
            restart_ok=False,
            restart_detail="inactive",
        )
        self.assertIn("* 재기동: 아니오", text)
        self.assertIn("inactive", text)

    def test_rollback_includes_restart(self) -> None:
        text = format_deploy_rollback(
            reason="pytest failed",
            restored="832d3bb",
            attempted_short="deadbeef",
            subjects=["bad change"],
            restart_ok=True,
            restart_detail="롤백 후 active",
        )
        self.assertIn("클라우드 배포 롤백", text)
        self.assertIn("* 재기동: 예", text)
        self.assertIn("롤백 후 active", text)
        self.assertIn("pytest failed", text)


class CloudDeployNotifySendLogTest(unittest.TestCase):
    def test_send_failure_is_logged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "deploy_notify.log"
            with mock.patch.object(cdn, "_LOG_FILE", log_path):
                with mock.patch(
                    "telegram.tel_send.send_message",
                    side_effect=RuntimeError("token missing"),
                ):
                    ok = cdn.send_deploy_message("hello\nworld")
            self.assertFalse(ok)
            text = log_path.read_text(encoding="utf-8")
            self.assertIn("FAIL telegram send", text)
            self.assertIn("token missing", text)

    def test_send_success_is_logged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "deploy_notify.log"
            with mock.patch.object(cdn, "_LOG_FILE", log_path):
                with mock.patch("telegram.tel_send.send_message"):
                    ok = cdn.send_deploy_message("ok body")
            self.assertTrue(ok)
            self.assertIn("OK telegram send", log_path.read_text(encoding="utf-8"))


class CloudUpdateScriptNotifyTest(unittest.TestCase):
    def test_script_logs_and_restart_fields(self) -> None:
        text = (Path(__file__).resolve().parents[1] / "scripts" / "cloud_update.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("cloud_deploy_notify", text)
        self.assertIn("notify_py success", text)
        self.assertIn("DEPLOY_NOTIFY_RESTART", text)
        self.assertIn("deploy_notify.log", text)
        self.assertIn("log_notify", text)
        self.assertIn("FAIL telegram kind=", text)
        self.assertIn("DEPLOY_NOTIFY_RESTART_OK", text)
        self.assertIn("systemctl restart", text)
        # notify python block must not swallow stderr
        self.assertNotIn('"$PYTHON" - <<\'PY\' 2>/dev/null', text)


if __name__ == "__main__":
    unittest.main()
