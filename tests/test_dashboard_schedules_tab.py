"""스케줄 현황 탭: 기록기, 건강 판정, API, HTML.
python -m pytest tests/test_dashboard_schedules_tab.py -q
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

KST = ZoneInfo("Asia/Seoul")
INDEX = ROOT / "dashboard" / "templates" / "index.html"


class ScheduleStatusRecorderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.status = base / "schedule_status.json"
        self.runs = base / "schedule_runs.jsonl"
        self.patches = [
            mock.patch("utils.schedule_status.STATUS_PATH", self.status),
            mock.patch("utils.schedule_status.RUNS_PATH", self.runs),
        ]
        for p in self.patches:
            p.start()
        from utils import schedule_status

        schedule_status._last_heartbeat_write.clear()
        self.mod = schedule_status

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_atomic_write_and_load(self) -> None:
        self.mod.record_job_start("buy", scheduler="exit", slot="09:10")
        self.mod.record_job_finish("buy", status="ok", duration_ms=12, slot="09:10")
        self.assertTrue(self.status.is_file())
        self.assertFalse(self.status.with_suffix(".json.tmp").exists())
        data = self.mod.load_schedule_status()
        self.assertEqual(data["jobs"]["buy"]["last_status"], "ok")
        runs = self.mod.load_recent_schedule_runs(10)
        self.assertEqual(runs[-1]["job_key"], "buy")

    def test_heartbeat_throttled_for_30_seconds(self) -> None:
        self.mod.record_scheduler_heartbeat("exit")
        first = json.loads(self.status.read_text(encoding="utf-8"))["schedulers"]["exit"]["heartbeat_at"]
        self.mod.record_scheduler_heartbeat("exit")
        second = json.loads(self.status.read_text(encoding="utf-8"))["schedulers"]["exit"]["heartbeat_at"]
        self.assertEqual(first, second)
        self.mod._last_heartbeat_write["exit"] = 0
        self.mod.record_scheduler_heartbeat("exit")
        third = json.loads(self.status.read_text(encoding="utf-8"))["schedulers"]["exit"]["heartbeat_at"]
        self.assertTrue(third)

    def test_ring_buffer_keeps_200_lines(self) -> None:
        for i in range(205):
            self.mod.record_job_finish("sell", status="ok", duration_ms=i, slot="09:15")
        lines = [ln for ln in self.runs.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 200)
        self.assertEqual(json.loads(lines[0])["duration_ms"], 5)

    def test_error_masked_and_truncated(self) -> None:
        raw = "token=abc123 account 1234567890 " + ("x" * 240)
        cleaned = self.mod.sanitize_error(raw)
        self.assertNotIn("abc123", cleaned)
        self.assertNotIn("1234567890", cleaned)
        self.assertLessEqual(len(cleaned), 200)
        self.mod.record_job_finish("renewal", status="error", error=raw, slot="08:55")
        saved = self.mod.load_schedule_status()["jobs"]["renewal"]["last_error"]
        self.assertNotIn("abc123", saved)

    def test_write_failure_is_swallowed(self) -> None:
        with mock.patch.object(self.mod, "_write_status_unlocked", side_effect=OSError("disk")):
            self.mod.record_scheduler_heartbeat("exit")
            self.mod.record_job_start("buy", scheduler="exit", slot="09:10")
            self.mod.record_job_finish("buy", status="ok", slot="09:10")

    def test_missing_or_corrupt_status_returns_empty(self) -> None:
        self.assertEqual(self.mod.load_schedule_status()["jobs"], {})
        self.status.write_text("{not-json", encoding="utf-8")
        self.assertEqual(self.mod.load_schedule_status()["schedulers"], {})


class ScheduleHealthTest(unittest.TestCase):
    def _eval(self, **kwargs):
        from dashboard.data_loader import evaluate_schedule_health

        base = dict(
            enabled=True,
            weekday_only=True,
            now=datetime(2026, 12, 24, 10, 0, tzinfo=KST),  # Thursday
            slots=["09:15"],
            job={},
            heartbeat_at="2026-12-24T09:59:00+09:00",
            grace_min=10,
            heartbeat_stale_sec=180,
        )
        base.update(kwargs)
        return evaluate_schedule_health(**base)

    def test_all_health_branches(self) -> None:
        self.assertEqual(self._eval(enabled=False)["health"], "off")
        weekend = self._eval(now=datetime(2026, 12, 26, 10, 0, tzinfo=KST), slots=["09:15"], job={})
        self.assertEqual(weekend["health"], "weekend_wait")
        self.assertNotEqual(weekend["health"], "missed")
        holiday = self._eval(
            now=datetime(2026, 12, 25, 10, 0, tzinfo=KST),
            slots=["09:15"],
            job={},
            trading_day_only=True,
            heartbeat_at="2026-12-25T09:59:00+09:00",
        )
        self.assertEqual(holiday["health"], "weekend_wait")
        self.assertNotEqual(holiday["health"], "missed")
        holiday_fail = self._eval(
            now=datetime(2026, 12, 31, 10, 0, tzinfo=KST),
            slots=["15:15"],
            job={"last_status": "error", "last_error": "매도 실패"},
            trading_day_only=True,
            heartbeat_at="2026-12-31T09:59:00+09:00",
        )
        self.assertEqual(holiday_fail["health"], "weekend_wait")
        self.assertIn("마지막 실행은 실패", holiday_fail["health_reason"])
        from dashboard.data_loader import _schedule_row_is_issue

        self.assertTrue(_schedule_row_is_issue({"health": "weekend_wait", "last_status": "error"}))
        self.assertFalse(_schedule_row_is_issue({"health": "weekend_wait", "last_status": "ok"}))
        self.assertEqual(self._eval(job={"last_status": "error", "today": "2026-12-24", "today_error_count": 1})["health"], "error")
        self.assertEqual(self._eval(heartbeat_at="2026-12-24T09:50:00+09:00")["health"], "stale")
        self.assertEqual(self._eval(job={"today": "2026-12-24", "slots": {}})["health"], "missed")
        self.assertEqual(
            self._eval(job={"last_status": "running", "today": "2026-12-24", "slots": {"09:15": {"status": "running"}}})["health"],
            "running",
        )
        self.assertEqual(
            self._eval(job={"last_status": "ok", "today": "2026-12-24", "slots": {"09:15": {"status": "ok"}}})["health"],
            "ok",
        )
        self.assertEqual(
            self._eval(now=datetime(2026, 12, 24, 8, 0, tzinfo=KST), heartbeat_at="", job={})["health"],
            "unknown",
        )
        before_first = self._eval(now=datetime(2026, 12, 24, 8, 0, tzinfo=KST), job={})
        self.assertEqual(before_first["health"], "ok")


class ScheduleApiAndHtmlTest(unittest.TestCase):
    def setUp(self) -> None:
        from dashboard import auth

        self.auth = auth
        self.username = "dashuser"
        self.password = "correct-horse-battery"
        self._auth_tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            "os.environ",
            {
                "DASHBOARD_USERNAME": self.username,
                "DASHBOARD_PASSWORD_HASH": auth.hash_password(self.password),
                "DASHBOARD_SECRET_KEY": "test-secret-key-not-for-prod",
                "DASHBOARD_AUTH_PATH": str(Path(self._auth_tmp.name) / "dashboard_auth.json"),
            },
            clear=False,
        )
        self.env.start()
        auth._fail_log.clear()
        from fastapi.testclient import TestClient
        from dashboard.app import app

        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.env.stop()
        self.auth._fail_log.clear()
        self._auth_tmp.cleanup()

    def test_api_requires_login_and_survives_bad_files(self) -> None:
        denied = self.client.get("/api/schedules")
        self.assertEqual(denied.status_code, 401)
        self.client.post("/login", data={"username": self.username, "password": self.password}, follow_redirects=False)
        with tempfile.TemporaryDirectory() as tmp:
            status = Path(tmp) / "schedule_status.json"
            runs = Path(tmp) / "schedule_runs.jsonl"
            status.write_text("{bad", encoding="utf-8")
            runs.write_text("not-json\n", encoding="utf-8")
            with mock.patch("utils.schedule_status.STATUS_PATH", status), mock.patch(
                "utils.schedule_status.RUNS_PATH", runs
            ), mock.patch("dashboard.data_loader._SCHED_CACHE", {"at": 0.0, "payload": None}):
                ok = self.client.get("/api/schedules")
        self.assertEqual(ok.status_code, 200)
        body = ok.json()
        self.assertIn("items", body)
        self.assertIn("today_timeline", body)
        self.assertIn("schedulers", body)
        self.assertEqual(len(body["schedulers"]), 5)

    def test_html_places_schedules_tab_and_stays_readonly(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        desktop = html.split('<div class="desktop-tabs', 1)[1].split("</div>", 1)[0]
        mobile = html.split('<div class="bottom-tabs"', 1)[1].split("</div>", 1)[0]
        menu = html.split('<div class="nav-menu-body">', 1)[1].split("</nav>", 1)[0]
        for block in (desktop, mobile, menu):
            self.assertLess(block.find('data-tab="overview"'), block.find('data-tab="schedules"'))
            self.assertLess(block.find('data-tab="schedules"'), block.find('data-tab="review"'))
        self.assertIn("스케줄 현황", html)
        self.assertIn("escapeHtml(it.last_error", html)
        self.assertIn("/api/schedules", html)
        panel = html.split('id="panel-schedules"', 1)[1].split('id="panel-review"', 1)[0]
        self.assertNotIn("강제 실행", panel)
        self.assertNotIn("지금 실행", panel)
        self.assertNotIn("onclick=\"run", panel)
        self.assertLess(panel.find('id="schedFilters"'), panel.find('id="schedFilterStatus"'))
        self.assertLess(panel.find('id="schedFilterStatus"'), panel.find('id="schedDetailTitle"'))
        self.assertIn("적용 필터:", html)
        self.assertIn("schedMatchesFilter", html)
        self.assertIn("today_timeline||[]).filter(row=>schedFilter==='all' || visibleKeys.has(row.job_key))", html)
        self.assertIn("schedFilters')?.addEventListener('click'", html)


if __name__ == "__main__":
    unittest.main()
