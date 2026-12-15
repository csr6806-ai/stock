"""GitHub 동기화 보안 검사 · 명령 (utils/git_sync.py · gitpush).  python -m unittest tests.test_git_sync"""

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from utils import git_sync as gs


class ProblemsTest(unittest.TestCase):
    def test_sensitive_names_and_secret_contents_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ok.py").write_text("PRICE = 100\n", encoding="utf-8")
            fake_token = "123456789" + ":" + "Ab1" * 12  # 소스에 토큰 형태 문자열을 두지 않도록 실행 중 조립
            (root / "leak.py").write_text(f"TOKEN = '{fake_token}'\n", encoding="utf-8")
            (root / "copy.py").write_text("KEY = 'abcdefghijklmnop1234'\n", encoding="utf-8")
            files = ["ok.py", "leak.py", "copy.py", "config/config.py", "logs/20261020_paper.csv", "BALANCE_한투.xlsx"]
            problems = gs.find_problems(files, root, secrets=["abcdefghijklmnop1234"])
        joined = "\n".join(problems)
        self.assertNotIn("ok.py", joined)
        self.assertIn("leak.py: 텔레그램 봇 토큰 포함", joined)
        self.assertIn("copy.py: config.py 시크릿 값 포함", joined)
        self.assertNotIn("abcdefghijklmnop1234", joined)  # 시크릿 값은 사유에 출력하지 않음
        for name in ("config/config.py", "logs/20261020_paper.csv", "BALANCE_한투.xlsx"):
            self.assertIn(f"{name}: 민감 파일 이름 규칙에 해당", joined)

    def test_default_message(self) -> None:
        self.assertEqual(gs.default_message(datetime(2026, 10, 20, 23, 40)), "auto: sync source code 2026-10-20 23:40")

    def test_gitignore_covers_requirements(self) -> None:
        text = (gs.ROOT / ".gitignore").read_text(encoding="utf-8")
        for rule in (
            "config/config.py", ".env", "*.xlsx", "*.csv", "logs/", "*.bak", "__pycache__/", ".venv/",
            "config/data/settings.json", "config/data/external_*.json", "!config/data/settings-default.json",
            "*token*.json", "*.jsonl", "*_lots.txt", "BALANCE_*",
        ):
            self.assertIn(rule, text)

    def test_account_length_secrets_are_scanned(self) -> None:
        """계좌번호·chat_id(8~10자)도 config 값 유출 검사에 포함."""
        fake_acc = "12345678"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "leak.py").write_text(f"ACC = '{fake_acc}'\n", encoding="utf-8")
            problems = gs.find_problems(["leak.py"], root, secrets=[fake_acc])
        self.assertTrue(any("config.py 시크릿 값" in p for p in problems))
        self.assertNotIn(fake_acc, "\n".join(problems))


class CommandTest(unittest.TestCase):
    def test_gitpush_routes_and_runs_in_background(self) -> None:
        from telegram.commands import git_cmd
        from telegram.commands.dispatch import dispatch_command

        with mock.patch.object(git_cmd.threading, "Thread") as thread:
            reply = dispatch_command("/gitpush 매수 기준 수정")
        self.assertIn("업로드를 시작합니다", reply)
        thread.return_value.start.assert_called_once()
        git_cmd._busy.release()
        with mock.patch.object(git_cmd.git_sync, "status_text", return_value="상태"):
            self.assertEqual(dispatch_command("gitpush status"), "상태")

    def test_no_changes(self) -> None:
        with mock.patch.object(gs, "ensure_repo", return_value=[]), \
                mock.patch.object(gs, "changed_files", return_value=[]), \
                mock.patch.object(gs, "_unpushed_commits", return_value=[]):
            result = gs.sync(notify=False)
        self.assertEqual((result.ok, result.message), (True, "수정된 파일이 없습니다."))

    def test_push_timeout_but_remote_updated_is_success(self) -> None:
        import subprocess

        def fake_git(*args, **kw):
            if args[0] == "push":
                raise subprocess.TimeoutExpired("git push", 180)
            return subprocess.CompletedProcess([], 0, "abc1234\n", "")

        with mock.patch.object(gs, "ensure_repo", return_value=[]), \
                mock.patch.object(gs, "changed_files", return_value=[]), \
                mock.patch.object(gs, "_unpushed_commits", return_value=["abc1234"]), \
                mock.patch.object(gs, "_pushed_to_remote", return_value=True), \
                mock.patch.object(gs, "git", side_effect=fake_git):
            result = gs.sync(notify=False)
        self.assertTrue(result.pushed)
        self.assertTrue(result.message.startswith(gs.SUCCESS_TEXT))

    def test_blocked_commit_is_reset(self) -> None:
        calls = []
        with mock.patch.object(gs, "ensure_repo", return_value=[]), \
                mock.patch.object(gs, "changed_files", return_value=["config/config.py"]), \
                mock.patch.object(gs, "_unpushed_commits", return_value=[]), \
                mock.patch.object(gs, "staged_files", return_value=["config/config.py"]), \
                mock.patch.object(gs, "git", side_effect=lambda *a, **k: calls.append(a)):
            result = gs.sync(notify=False)
        self.assertFalse(result.ok)
        self.assertIn("보안 검사에서 업로드를 중단", result.message)
        self.assertIn(("reset", "-q"), calls)
        self.assertNotIn("commit", [c[0] for c in calls])


class StartupPullTest(unittest.TestCase):
    def test_skip_env(self) -> None:
        with mock.patch.dict(os.environ, {gs.SKIP_STARTUP_PULL_ENV: "1"}, clear=False):
            result = gs.pull_latest_on_start()
        self.assertTrue(result.ok)
        self.assertFalse(result.updated)
        self.assertIn("생략", result.message)

    def test_already_up_to_date(self) -> None:
        import subprocess

        def fake_git(*args, **kw):
            cmd = args[0]
            if cmd == "rev-parse":
                return subprocess.CompletedProcess([], 0, "abc1234\n", "")
            return subprocess.CompletedProcess([], 0, "", "")

        with mock.patch.object(gs, "ROOT", Path(tempfile.mkdtemp())), \
                mock.patch.object(gs, "git", side_effect=fake_git), \
                mock.patch.dict(os.environ, {gs.SKIP_STARTUP_PULL_ENV: ""}, clear=False):
            (gs.ROOT / ".git").mkdir()
            result = gs.pull_latest_on_start()
        self.assertTrue(result.ok)
        self.assertFalse(result.updated)
        self.assertIn("이미 최신", result.message)

    def test_updates_when_remote_ahead(self) -> None:
        import subprocess

        heads = {"HEAD": "aaa1111", "origin/main": "bbb2222"}

        def fake_git(*args, **kw):
            cmd = args[0]
            if cmd == "rev-parse":
                target = args[-1]
                if target == "HEAD":
                    out = heads["HEAD"]
                elif "origin/" in target:
                    out = heads["origin/main"]
                else:
                    out = heads["HEAD"]
                return subprocess.CompletedProcess([], 0, out + "\n", "")
            if cmd == "fetch":
                return subprocess.CompletedProcess([], 0, "", "")
            if cmd == "pull":
                heads["HEAD"] = heads["origin/main"]
                return subprocess.CompletedProcess([], 0, "Updating aaa1111..bbb2222\n", "")
            if cmd == "log":
                return subprocess.CompletedProcess([], 0, "fix startup pull\n", "")
            return subprocess.CompletedProcess([], 0, "", "")

        with mock.patch.object(gs, "ROOT", Path(tempfile.mkdtemp())), \
                mock.patch.object(gs, "git", side_effect=fake_git), \
                mock.patch.dict(os.environ, {gs.SKIP_STARTUP_PULL_ENV: ""}, clear=False):
            (gs.ROOT / ".git").mkdir()
            result = gs.pull_latest_on_start()
        self.assertTrue(result.ok)
        self.assertTrue(result.updated)
        self.assertIn("aaa1111 → bbb2222", result.message)
        self.assertIn("fix startup pull", result.message)

    def test_pull_failure_does_not_raise(self) -> None:
        import subprocess

        def fake_git(*args, **kw):
            cmd = args[0]
            if cmd == "rev-parse":
                target = args[-1]
                out = "bbb2222" if "origin/" in str(target) else "aaa1111"
                return subprocess.CompletedProcess([], 0, out + "\n", "")
            if cmd == "fetch":
                return subprocess.CompletedProcess([], 0, "", "")
            if cmd == "pull":
                return subprocess.CompletedProcess([], 1, "", "fatal: Not possible to fast-forward")
            return subprocess.CompletedProcess([], 0, "aaa1111\n", "")

        with mock.patch.object(gs, "ROOT", Path(tempfile.mkdtemp())), \
                mock.patch.object(gs, "git", side_effect=fake_git), \
                mock.patch.dict(os.environ, {gs.SKIP_STARTUP_PULL_ENV: ""}, clear=False):
            (gs.ROOT / ".git").mkdir()
            result = gs.pull_latest_on_start()
        self.assertFalse(result.ok)
        self.assertFalse(result.updated)
        self.assertIn("로컬 코드로 기동 계속", result.message)


if __name__ == "__main__":
    unittest.main()
