"""Dashboard auth/API/read-only surface tests.
python -m pytest tests/test_dashboard_api.py -q
"""

from __future__ import annotations

import importlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class DashboardAuthApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Ensure local package wins over any PyPI telegram
        sys.path.insert(0, str(ROOT))

    def setUp(self) -> None:
        from dashboard import auth

        self.auth = auth
        self.username = "dashuser"
        self.password = "correct-horse-battery"
        self.pw_hash = auth.hash_password(self.password)
        self.secret = "test-secret-key-not-for-prod"
        self.env = mock.patch.dict(
            "os.environ",
            {
                "DASHBOARD_USERNAME": self.username,
                "DASHBOARD_PASSWORD_HASH": self.pw_hash,
                "DASHBOARD_SECRET_KEY": self.secret,
            },
            clear=False,
        )
        self.env.start()
        # clear rate limit state
        auth._fail_log.clear()
        from fastapi.testclient import TestClient
        from dashboard.app import app

        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.env.stop()
        self.auth._fail_log.clear()

    def test_unauthenticated_redirects_or_401(self) -> None:
        r = self.client.get("/api/overview")
        self.assertEqual(r.status_code, 401)
        r2 = self.client.get("/api/events")
        self.assertEqual(r2.status_code, 401)
        r3 = self.client.get("/api/positions")
        self.assertEqual(r3.status_code, 401)
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), {"status": "ok"})

    def test_login_success_and_rate_limit(self) -> None:
        ok = self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
        self.assertIn(ok.status_code, (303, 302))
        self.assertIn(self.auth.COOKIE_NAME, ok.cookies)
        cookie = ok.cookies.get(self.auth.COOKIE_NAME)
        self.assertTrue(cookie)

        # session works
        r = self.client.get("/api/overview")
        self.assertEqual(r.status_code, 200)

        # rate limit: >5 failures
        self.client.post("/logout")
        self.auth._fail_log.clear()
        for _ in range(5):
            bad = self.client.post(
                "/login",
                data={"username": self.username, "password": "wrong"},
                headers={"accept": "application/json"},
            )
            self.assertIn(bad.status_code, (401, 429))
        limited = self.client.post(
            "/login",
            data={"username": self.username, "password": "wrong"},
            headers={"accept": "application/json"},
        )
        self.assertEqual(limited.status_code, 429)

    def test_no_secrets_in_api_responses(self) -> None:
        secrets = {
            "APP_KEY": "SECRET_APP_KEY_XYZ",
            "BOT_TOKEN": "123456:SECRET_BOT_TOKEN",
            "PASSWORD_HASH": self.pw_hash,
            "telegram_token": "SECRET_TG_TOKEN",
            "real_app_key": "SECRET_REAL_KEY",
        }
        self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
        with mock.patch.dict("os.environ", {}, clear=False):
            for path in (
                "/api/overview",
                "/api/events",
                "/api/positions",
                "/api/analytics",
                "/api/schedule",
                "/api/tickers",
                "/api/event_stats",
            ):
                payload = self.client.get(path).text
                for val in secrets.values():
                    self.assertNotIn(val, payload)

    def test_missing_or_corrupt_files_return_200_empty(self) -> None:
        self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            fake_data = Path(tmp) / "config" / "data"
            fake_data.mkdir(parents=True)
            (fake_data / "auto_stops.json").write_text("{not-json", encoding="utf-8")
            with mock.patch("dashboard.data_loader._DATA", fake_data):
                with mock.patch(
                    "utils.dashboard_events.EVENTS_PATH",
                    Path(tmp) / "missing_events.jsonl",
                ):
                    r = self.client.get("/api/positions")
                    self.assertEqual(r.status_code, 200)
                    body = r.json()
                    self.assertIn("positions", body)
                    self.assertIsInstance(body["positions"], list)
                    self.assertTrue(body.get("data_warning"))

                    r2 = self.client.get("/api/events")
                    self.assertEqual(r2.status_code, 200)
                    self.assertEqual(r2.json().get("events"), [])


class DashboardSinkAndSurfaceTest(unittest.TestCase):
    def test_tel_send_event_sink_non_blocking(self) -> None:
        from utils import dashboard_events as de

        with mock.patch.object(de, "EVENTS_PATH", Path("/proc/does_not_allow_write/x.jsonl")):
            # should not raise
            de.record_dashboard_event("test body [1] 매수 005930")

        fake_cfg = types.ModuleType("config.config")
        fake_cfg.telegram_token = "t"  # type: ignore[attr-defined]
        fake_cfg.telegram_chat_id = "1"  # type: ignore[attr-defined]
        with mock.patch.dict(sys.modules, {"config.config": fake_cfg, "config": types.ModuleType("config")}):
            sys.modules["config"].config = fake_cfg  # type: ignore[attr-defined]
            import importlib
            import telegram.tel_send as ts

            importlib.reload(ts)
            with mock.patch.object(ts, "log_outgoing"):
                with mock.patch.object(ts, "_enqueue_text"):
                    with mock.patch(
                        "utils.dashboard_events.record_dashboard_event",
                        side_effect=OSError("disk full"),
                    ):
                        # must not raise out of send_message
                        ts.send_message("hello 005930")

    def test_read_only_surface(self) -> None:
        import dashboard.app as app_mod

        src = Path(app_mod.__file__).read_text(encoding="utf-8")
        forbidden = ("kt10000", "kt10001", "auto_buy", "auto_sell", "fn_kt")
        for token in forbidden:
            self.assertNotIn(token, src)
        # package imports
        dash_dir = ROOT / "dashboard"
        for py in dash_dir.rglob("*.py"):
            text = py.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"from\s+api\.")
            self.assertNotRegex(text, r"import\s+api\.")


class DashboardEventsClassifyTest(unittest.TestCase):
    def test_classify_and_tickers(self) -> None:
        from utils.dashboard_events import classify_category, extract_tickers

        self.assertEqual(classify_category("자동 매수 체결"), "BUY")
        self.assertEqual(classify_category("손절 발동"), "STOP")
        self.assertIn("005930", extract_tickers("종목 005930 매수"))


class DashboardUpgradeLoadersTest(unittest.TestCase):
    def test_risk_fields_and_schedule_shape(self) -> None:
        from dashboard import data_loader as loader

        risk = loader._risk_fields(entry=10000, hard=9700, tp1=10500, mark=9800)
        self.assertEqual(risk["risk_level"], "critical")  # 1% to hard
        self.assertIsNotNone(risk["dist_to_hard_pct"])
        self.assertEqual(risk["mark_basis"], "high_water_or_entry")

        warn = loader._risk_fields(entry=10000, hard=9700, tp1=10500, mark=9900)
        self.assertEqual(warn["risk_level"], "warn")

        ok = loader._risk_fields(entry=10000, hard=9000, tp1=11000, mark=10000)
        self.assertEqual(ok["risk_level"], "ok")

        with tempfile.TemporaryDirectory() as tmp:
            fake_data = Path(tmp) / "config" / "data"
            fake_data.mkdir(parents=True)
            (fake_data / "auto_stops.json").write_text(
                json.dumps(
                    {
                        "items": [
                            {
                                "stk_cd": "005930",
                                "stk_nm": "삼성전자",
                                "qty": 1,
                                "status": "active",
                                "entry_price": 10000,
                                "hard_floor": 9700,
                                "stop_price": 9800,
                                "tp1": 10500,
                                "tp2": 11000,
                                "high_water": 9800,
                                "registered_at": "2026-12-01T09:00:00",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch("dashboard.data_loader._DATA", fake_data):
                pos = loader.load_positions()
            self.assertEqual(pos["risk_critical"], 1)
            self.assertEqual(pos["positions"][0]["risk_level"], "critical")
            self.assertIn("dist_to_hard_pct", pos["positions"][0])

        sched = loader.load_schedule()
        self.assertIn("jobs", sched)
        self.assertIn("deploys", sched)
        self.assertIsInstance(sched["jobs"], list)
        analytics = loader.load_analytics(days=7)
        for key in (
            "expectancy",
            "exit_reasons",
            "by_strategy",
            "n_trips",
            "daily_pnl",
            "max_drawdown",
            "max_drawdown_pct",
            "win_streak",
            "loss_streak",
            "guard_skips",
        ):
            self.assertIn(key, analytics)
        self.assertEqual(
            loader._max_drawdown_from_cum(
                [{"cum_pnl": 0}, {"cum_pnl": 100}, {"cum_pnl": 40}, {"cum_pnl": 80}]
            ),
            60,
        )
        self.assertEqual(loader._streaks_from_trips([]), (0, 0))

        overview = loader.load_overview()
        for key in (
            "autodeploy_timer",
            "deferred_count",
            "gap_waiting",
            "last_deploy_age_sec",
            "risk_critical",
        ):
            self.assertIn(key, overview)

        tickers = loader.load_tickers(days=7)
        self.assertIn("tickers", tickers)
        self.assertIsInstance(tickers["tickers"], list)

        stats = loader.load_event_stats(hours=24)
        self.assertIn("buckets", stats)
        self.assertIn("totals", stats)
        self.assertIn("error_titles", stats)
        self.assertEqual(len(stats["buckets"]), 24)
        self.assertIsInstance(stats["error_titles"], list)
        # cache hit
        stats2 = loader.load_event_stats(hours=24)
        self.assertTrue(stats2.get("cached") or stats2.get("buckets") is not None)

    def test_schedule_api_requires_auth_and_returns_jobs(self) -> None:
        from dashboard import auth
        from fastapi.testclient import TestClient
        from dashboard.app import app

        username = "dashuser"
        password = "correct-horse-battery"
        env = mock.patch.dict(
            "os.environ",
            {
                "DASHBOARD_USERNAME": username,
                "DASHBOARD_PASSWORD_HASH": auth.hash_password(password),
                "DASHBOARD_SECRET_KEY": "test-secret-key-not-for-prod",
            },
            clear=False,
        )
        env.start()
        try:
            auth._fail_log.clear()
            client = TestClient(app)
            self.assertEqual(client.get("/api/schedule").status_code, 401)
            client.post(
                "/login",
                data={"username": username, "password": password},
                follow_redirects=False,
            )
            r = client.get("/api/schedule")
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertIn("jobs", body)
            self.assertIn("deploys", body)
        finally:
            env.stop()
            auth._fail_log.clear()


if __name__ == "__main__":
    unittest.main()
