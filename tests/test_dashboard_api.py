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
        self._auth_tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            "os.environ",
            {
                "DASHBOARD_USERNAME": self.username,
                "DASHBOARD_PASSWORD_HASH": self.pw_hash,
                "DASHBOARD_SECRET_KEY": self.secret,
                "DASHBOARD_AUTH_PATH": str(Path(self._auth_tmp.name) / "dashboard_auth.json"),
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
        self._auth_tmp.cleanup()

    def test_unauthenticated_redirects_or_401(self) -> None:
        r = self.client.get("/api/overview")
        self.assertEqual(r.status_code, 401)
        r2 = self.client.get("/api/events")
        self.assertEqual(r2.status_code, 401)
        r3 = self.client.get("/api/positions")
        self.assertEqual(r3.status_code, 401)
        r4 = self.client.get("/api/enhancement-history")
        self.assertEqual(r4.status_code, 401)
        r5 = self.client.get("/api/events/stream")
        self.assertEqual(r5.status_code, 401)
        r6 = self.client.get("/api/schedules")
        self.assertEqual(r6.status_code, 401)
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        body = health.json()
        self.assertEqual(body.get("status"), "ok")
        self.assertEqual(body.get("ui_version"), "6.20")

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
        with self.client.stream("GET", "/api/events/stream") as stream:
            self.assertEqual(stream.status_code, 200)
            self.assertIn("text/event-stream", stream.headers.get("content-type", ""))
            self.assertEqual(stream.headers.get("cache-control"), "no-cache")
            first = next(stream.iter_text())
            self.assertIn("event: ping", first)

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
                "/api/review",
                "/api/enhancement-history",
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

    def test_analytics_api_sanitizes_non_finite_numbers(self) -> None:
        self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
        payload = {
            "days": 30,
            "n_trips": 1,
            "win_rate": float("nan"),
            "daily_pnl": [{"date": "2026-12-25", "pnl": float("inf"), "cum_pnl": 100}],
            "as_of": "2026-12-27T15:00:00+09:00",
        }
        with mock.patch("dashboard.app.loader.load_analytics", return_value=payload):
            res = self.client.get("/api/analytics", params={"days": 30})
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("NaN", res.text)
        self.assertNotIn("Infinity", res.text)
        body = res.json()
        self.assertIsNone(body["win_rate"])
        self.assertIsNone(body["daily_pnl"][0]["pnl"])
        self.assertEqual(body["n_trips"], 1)

    def test_positions_api_exposes_name_not_code(self) -> None:
        self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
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
                                "qty": 10,
                                "status": "watching",
                                "entry_price": 70000,
                                "stop_price": 65000,
                                "hard_floor": 64000,
                                "tp1": 75000,
                                "tp2": 80000,
                                "high_water": 72000,
                                "registered_at": "2026-01-01T10:00:00",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with mock.patch("dashboard.data_loader._DATA", fake_data):
                r = self.client.get("/api/positions")
            self.assertEqual(r.status_code, 200)
            pos = r.json()["positions"][0]
            self.assertEqual(pos["name"], "삼성전자")
            self.assertNotIn("code", pos)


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


class DashboardEnhancementHistoryTest(unittest.TestCase):
    def test_groups_daily_weekly_and_source(self) -> None:
        from dashboard.data_loader import load_enhancement_history

        notices = [
            {
                "id": "n1",
                "at": "2026-12-22T10:00:00",
                "title": "월요일 변경",
                "summary": "첫 반영",
                "details": ["상세 A"],
                "files": ["dashboard/app.py", "config/config.py"],
                "pr": 10,
            },
            {
                "id": "n2",
                "at": "2026-12-24T08:00:00",
                "title": "수요일 변경",
                "summary": "둘째 반영",
                "details": ["상세 B"],
                "files": ["dashboard/templates/index.html"],
                "pr": 11,
            },
        ]
        with mock.patch("utils.changelog.load_change_notices", return_value=notices):
            payload = load_enhancement_history()
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["daily"][0]["date"], "2026-12-24")
        self.assertEqual(payload["daily"][1]["date"], "2026-12-22")
        self.assertTrue(payload["weekly"])
        self.assertEqual(payload["weekly"][0]["count"], 2)
        files = payload["source"][0]["files"]
        self.assertIn("dashboard/templates/index.html", files)
        self.assertNotIn("config/config.py", payload["source"][1]["files"])
        blob = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("SECRET", blob)

    def test_history_api_requires_login_and_returns_groups(self) -> None:
        from fastapi.testclient import TestClient
        from dashboard.app import app
        from dashboard import auth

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
            client = TestClient(app)
            denied = client.get("/api/enhancement-history")
            self.assertEqual(denied.status_code, 401)
            client.post("/login", data={"username": username, "password": password}, follow_redirects=False)
            ok = client.get("/api/enhancement-history")
            self.assertEqual(ok.status_code, 200)
            body = ok.json()
            for key in ("weekly", "daily", "source", "count", "as_of"):
                self.assertIn(key, body)
            self.assertIsInstance(body["daily"], list)
            self.assertIsInstance(body["weekly"], list)
            self.assertIsInstance(body["source"], list)
        finally:
            env.stop()


class DashboardPasswordChangeTest(unittest.TestCase):
    def setUp(self) -> None:
        from dashboard import auth

        self.auth = auth
        self.username = "dashuser"
        self.password = "correct-horse-battery"
        self.new_password = "new-horse-battery"
        self.pw_hash = auth.hash_password(self.password)
        self._auth_tmp = tempfile.TemporaryDirectory()
        self.auth_path = Path(self._auth_tmp.name) / "dashboard_auth.json"
        self.env = mock.patch.dict(
            "os.environ",
            {
                "DASHBOARD_USERNAME": self.username,
                "DASHBOARD_PASSWORD_HASH": self.pw_hash,
                "DASHBOARD_SECRET_KEY": "test-secret-key-not-for-prod",
                "DASHBOARD_AUTH_PATH": str(self.auth_path),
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

    def _login(self, password: str):
        return self.client.post(
            "/login",
            data={"username": self.username, "password": password},
            follow_redirects=False,
        )

    def test_password_change_requires_login(self) -> None:
        r = self.client.post(
            "/account/password",
            data={
                "current_password": self.password,
                "new_password": self.new_password,
                "confirm_password": self.new_password,
            },
        )
        self.assertEqual(r.status_code, 401)
        self.assertFalse(self.auth_path.exists())

    def test_password_change_rejects_wrong_current_and_mismatch(self) -> None:
        self.assertIn(self._login(self.password).status_code, (302, 303))
        bad = self.client.post(
            "/account/password",
            data={
                "current_password": "wrong-password",
                "new_password": self.new_password,
                "confirm_password": self.new_password,
            },
        )
        self.assertEqual(bad.status_code, 401)
        self.assertIn("현재 비밀번호", bad.json().get("detail", ""))
        mismatch = self.client.post(
            "/account/password",
            data={
                "current_password": self.password,
                "new_password": self.new_password,
                "confirm_password": "different-horse",
            },
        )
        self.assertEqual(mismatch.status_code, 400)
        self.assertFalse(self.auth_path.exists())

    def test_password_change_updates_login_and_keeps_session(self) -> None:
        self.assertIn(self._login(self.password).status_code, (302, 303))
        old_cookie = self.client.cookies.get(self.auth.COOKIE_NAME)
        changed = self.client.post(
            "/account/password",
            data={
                "current_password": self.password,
                "new_password": self.new_password,
                "confirm_password": self.new_password,
            },
        )
        self.assertEqual(changed.status_code, 200)
        self.assertTrue(changed.json().get("ok"))
        self.assertTrue(self.auth_path.is_file())
        saved = json.loads(self.auth_path.read_text(encoding="utf-8"))
        self.assertTrue(str(saved.get("password_hash", "")).startswith("pbkdf2_sha256$"))
        self.assertNotIn(self.new_password, self.auth_path.read_text(encoding="utf-8"))
        self.assertNotIn(self.password, self.auth_path.read_text(encoding="utf-8"))
        self.assertEqual(self.client.get("/api/overview").status_code, 200)

        self.client.post("/logout")
        self.assertEqual(self._login(self.password).status_code, 401)
        self.assertIn(self._login(self.new_password).status_code, (302, 303))
        self.assertEqual(self.client.get("/api/overview").status_code, 200)

        stale = self.client
        stale.cookies.set(self.auth.COOKIE_NAME, old_cookie)
        # old cookie should no longer authorize after password change
        self.assertIsNone(self.auth.read_session_token(old_cookie))

    def test_overview_trade_filters_use_fill_history(self) -> None:
        from utils import dashboard_events as de
        from utils import trade_log_paths as paths

        self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "logs"
            log_dir.mkdir()
            # 2026-12-30 is a trading day. Holiday and weekend files are ignored.
            (log_dir / "20261230_paper.csv").write_text(
                "체결시간,종목명,매수매도,가격,수량,전략,남은주식수량,종목코드\n"
                "2026-12-30 09:15:02,한화손해보험,매수,5200,3,auto_buy,3,000370\n"
                "2026-12-30 10:40:11,한화손해보험,매도,5400,3,auto_sell,0,000370\n"
                "2026-12-30 14:05:44,카카오,매도,41000,2,stls_손절,0,035720\n",
                encoding="utf-8",
            )
            events_path = log_dir / "dashboard_events.jsonl"
            events_path.write_text(
                json.dumps(
                    {
                        "ts": "2026-12-25T11:15:31+09:00",
                        "category": "BUY",
                        "title": "KIS auto buy 오류(가드 Fail-safe)",
                        "body": "KIS auto buy 오류",
                        "names": [],
                    },
                    ensure_ascii=False,
                )
                + "\n"
                + json.dumps(
                    {
                        "ts": "2026-12-25T11:15:33+09:00",
                        "category": "STOP",
                        "title": "[한투] 리스크 펄스",
                        "body": "카카오 손절 놓침",
                        "names": ["카카오"],
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(paths, "_LOG_DIR", log_dir), mock.patch.object(
                de, "EVENTS_PATH", events_path
            ):
                buy = self.client.get("/api/events", params={"category": "BUY"})
                sell = self.client.get("/api/events", params={"category": "SELL"})
                whole = self.client.get("/api/events")
            self.assertEqual(buy.status_code, 200)
            buy_body = buy.json()
            buy_titles = [ev.get("title") or "" for ev in buy_body.get("events") or []]
            self.assertTrue(any("한화손해보험" in title for title in buy_titles))
            self.assertFalse(any("auto buy 오류" in title for title in buy_titles))
            self.assertEqual(buy_body["fill_summary"]["count"], 1)
            self.assertEqual(buy_body["fill_summary"]["name_count"], 1)
            self.assertIn("09:15:02", (buy_body["events"][0].get("body") or ""))
            self.assertNotIn("매도 금액", buy_body["events"][0].get("body") or "")
            self.assertNotIn("000370", buy.text)

            sell_body = sell.json()
            sell_titles = [ev.get("title") or "" for ev in sell_body.get("events") or []]
            self.assertTrue(any("한화손해보험" in title for title in sell_titles))
            self.assertTrue(any("카카오" in title for title in sell_titles))
            self.assertFalse(any("리스크 펄스" in title for title in sell_titles))
            self.assertEqual(sell_body["fill_summary"]["sell_count"], 1)
            self.assertEqual(sell_body["fill_summary"]["stop_count"], 1)
            self.assertEqual(sell_body["fill_summary"]["stop_amount"], 82000)
            self.assertEqual(sell_body["fill_summary"]["take_amount"], 0)
            stop_event = next(ev for ev in sell_body["events"] if ev.get("category") == "STOP")
            self.assertIn("매도 82,000원", stop_event.get("title") or "")
            self.assertIn("매도 금액 82,000원", stop_event.get("body") or "")
            plain_sell = next(ev for ev in sell_body["events"] if ev.get("category") == "SELL")
            self.assertNotIn("매도 금액", plain_sell.get("body") or "")
            self.assertNotIn("035720", sell.text)

            whole_events = whole.json().get("events") or []
            whole_titles = [ev.get("title") or "" for ev in whole_events]
            self.assertTrue(any("auto buy 오류" in title for title in whole_titles))
            error_rows = [ev for ev in whole_events if "auto buy 오류" in str(ev.get("title") or "")]
            self.assertTrue(error_rows)
            self.assertTrue(all(ev.get("category") == "ERROR" for ev in error_rows))

    def test_overview_sell_filter_marks_take_profit_fills(self) -> None:
        from dashboard import data_loader as loader
        from trading import trade_journal
        from utils import trade_log_paths as paths

        self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "logs"
            log_dir.mkdir()
            (log_dir / "20261230_paper.csv").write_text(
                "체결시간,종목명,매수매도,가격,수량,전략,남은주식수량,종목코드\n"
                "2026-12-30 10:40:11,한화손해보험,매도,5400,3,auto_sell,0,000370\n"
                "2026-12-30 11:05:00,삼성전자,매도,78000,1,stls_익절,0,005930\n"
                "2026-12-30 13:10:00,카카오,매도,42000,2,auto_stop,0,035720\n"
                "2026-12-30 14:05:44,카카오,매도,41000,2,stls_손절,0,035720\n",
                encoding="utf-8",
            )
            journal = root / "order_journal.csv"
            journal.write_text(
                "일시,모드,코드,종목명,구분,수량,전략,사유,종합,수급,차트,섹터,시황,유동성,재료\n"
                "2026-12-30 13:09:40,paper,035720,카카오,sell,2,auto_stop,1차 익절 (터치 확인) · 현재가 42,000원 · 손절가 40,000원,,,,,,,\n",
                encoding="utf-8",
            )
            with mock.patch.object(paths, "_LOG_DIR", log_dir), mock.patch.object(
                trade_journal, "JOURNAL_PATH", journal
            ), mock.patch.object(loader, "_load_sell_journal", wraps=loader._load_sell_journal):
                sell = self.client.get("/api/events", params={"category": "SELL"})
            self.assertEqual(sell.status_code, 200)
            body = sell.json()
            by_name = {}
            for ev in body.get("events") or []:
                by_name.setdefault(ev.get("names", [""])[0], []).append(ev)
            take_rows = [ev for ev in body.get("events") or [] if ev.get("category") == "TAKE"]
            self.assertEqual(body["fill_summary"]["take_count"], 2)
            self.assertEqual(body["fill_summary"]["stop_count"], 1)
            self.assertEqual(body["fill_summary"]["sell_count"], 1)
            self.assertEqual(body["fill_summary"]["take_amount"], 162000)
            self.assertEqual(body["fill_summary"]["stop_amount"], 82000)
            self.assertEqual(len(take_rows), 2)
            self.assertTrue(any(ev.get("side_label") == "익절" for ev in take_rows))
            self.assertTrue(any("1차 익절" in (ev.get("body") or "") for ev in take_rows))
            self.assertTrue(any("매도 금액 78,000원" in (ev.get("body") or "") for ev in take_rows))
            self.assertTrue(any("매도 84,000원" in (ev.get("title") or "") for ev in take_rows))
            self.assertNotIn("005930", sell.text)
            self.assertNotIn("035720", sell.text)

    def test_overview_schedule_deploy_filters_use_real_records(self) -> None:
        from dashboard import data_loader as loader
        from utils import changelog as cl
        from utils import dashboard_events as de
        from utils import ops_events as ops
        from utils import schedule_status as sched

        self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "logs"
            pick_dir = log_dir / "nextday_pick"
            notice_dir = root / "config" / "data"
            pick_dir.mkdir(parents=True)
            notice_dir.mkdir(parents=True)
            (log_dir / "schedule_runs.jsonl").write_text(
                json.dumps(
                    {
                        "at": "2026-12-25T09:00:04+09:00",
                        "job_key": "buy",
                        "scheduler": "exit",
                        "slot": "09:00",
                        "status": "ok",
                        "duration_ms": 1200,
                        "error": "",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            (pick_dir / "pick_history.jsonl").write_text(
                json.dumps(
                    {
                        "run_at": "2026-12-25T21:00:11",
                        "mode": "nextday",
                        "picks": [
                            {"code": "005930", "name": "삼성전자"},
                            {"code": "000660", "name": "SK하이닉스"},
                        ],
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            (pick_dir / "morning_history.jsonl").write_text("", encoding="utf-8")
            (notice_dir / "change_notices.jsonl").write_text(
                json.dumps(
                    {
                        "id": "n-test",
                        "at": "2026-12-25T18:10:00",
                        "title": "개요 필터 수정",
                        "summary": "실제 기록만 표시",
                        "details": ["스케줄 실행 이력을 표시"],
                        "pr": 199,
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            ops_path = log_dir / "ops" / "events.jsonl"
            ops_path.parent.mkdir()
            ops_path.write_text(
                json.dumps(
                    {
                        "at": "2026-12-25T11:15:34",
                        "source": "autobuy",
                        "level": "error",
                        "message": "float() NAType",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            events_path = log_dir / "dashboard_events.jsonl"
            events_path.write_text(
                json.dumps(
                    {
                        "ts": "2026-12-25T11:20:00+09:00",
                        "category": "SCHEDULE",
                        "title": "watch 추천 스케줄 문구",
                        "body": "이 알림에는 추천과 스케줄 글자만 있습니다",
                        "names": [],
                        "source": "telegram",
                    },
                    ensure_ascii=False,
                )
                + "\n"
                + json.dumps(
                    {
                        "ts": "2026-12-25T11:21:00+09:00",
                        "category": "DEPLOY",
                        "title": "cloud 배포 오류 문구",
                        "body": "배포와 오류라는 글자만 있는 알림",
                        "names": [],
                        "source": "telegram",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(sched, "RUNS_PATH", log_dir / "schedule_runs.jsonl"), mock.patch.object(
                loader, "_PICK_HISTORY", pick_dir / "pick_history.jsonl"
            ), mock.patch.object(loader, "_MORNING_HISTORY", pick_dir / "morning_history.jsonl"), mock.patch.object(
                cl, "ROOT", root
            ), mock.patch.object(ops, "EVENTS_PATH", ops_path), mock.patch.object(de, "EVENTS_PATH", events_path):
                sched_res = self.client.get("/api/events", params={"category": "SCHEDULE"})
                deploy_res = self.client.get("/api/events", params={"category": "DEPLOY"})
            self.assertEqual(sched_res.status_code, 200)
            sched_body = sched_res.json()
            sched_text = sched_res.text
            self.assertIn("정기 자동매수", sched_text)
            self.assertIn("09:00:04", sched_text)
            self.assertIn("삼성전자", sched_text)
            self.assertIn("SK하이닉스", sched_text)
            self.assertNotIn("watch 추천 스케줄 문구", sched_text)
            self.assertNotIn("005930", sched_text)
            self.assertEqual(sched_body["history_summary"]["schedule_count"], 1)
            self.assertEqual(sched_body["history_summary"]["recommend_count"], 1)

            self.assertEqual(deploy_res.status_code, 200)
            deploy_text = deploy_res.text
            self.assertIn("PR #199", deploy_text)
            self.assertIn("개요 필터 수정", deploy_text)
            self.assertIn("float() NAType", deploy_text)
            self.assertIn("11:15:34", deploy_text)
            self.assertNotIn("cloud 배포 오류 문구", deploy_text)
            self.assertEqual(deploy_res.json()["history_summary"]["deploy_count"], 1)
            self.assertEqual(deploy_res.json()["history_summary"]["error_count"], 1)

    def test_deploy_filter_keeps_older_errors_on_first_page(self) -> None:
        from dashboard import data_loader as loader
        from utils import changelog as cl
        from utils import dashboard_events as de
        from utils import ops_events as ops
        from utils import schedule_status as sched

        self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "logs"
            pick_dir = log_dir / "nextday_pick"
            notice_dir = root / "config" / "data"
            pick_dir.mkdir(parents=True)
            notice_dir.mkdir(parents=True)
            (log_dir / "schedule_runs.jsonl").write_text("", encoding="utf-8")
            (pick_dir / "pick_history.jsonl").write_text("", encoding="utf-8")
            (pick_dir / "morning_history.jsonl").write_text("", encoding="utf-8")
            notices = []
            for idx in range(12):
                notices.append(
                    json.dumps(
                        {
                            "id": f"n-{idx}",
                            "at": f"2026-12-27T14:{idx:02d}:00",
                            "title": f"최근 배포 {idx}",
                            "summary": "배포 기록",
                            "details": ["배포 상세"],
                            "pr": 300 + idx,
                        },
                        ensure_ascii=False,
                    )
                )
            (notice_dir / "change_notices.jsonl").write_text("\n".join(notices) + "\n", encoding="utf-8")
            ops_path = log_dir / "ops" / "events.jsonl"
            ops_path.parent.mkdir()
            ops_path.write_text(
                json.dumps(
                    {
                        "at": "2026-12-20T15:57:17+09:00",
                        "source": "autobuy",
                        "level": "error",
                        "message": "오래된 운영 오류",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            events_path = log_dir / "dashboard_events.jsonl"
            events_path.write_text("", encoding="utf-8")
            with mock.patch.object(sched, "RUNS_PATH", log_dir / "schedule_runs.jsonl"), mock.patch.object(
                loader, "_PICK_HISTORY", pick_dir / "pick_history.jsonl"
            ), mock.patch.object(loader, "_MORNING_HISTORY", pick_dir / "morning_history.jsonl"), mock.patch.object(
                cl, "ROOT", root
            ), mock.patch.object(ops, "EVENTS_PATH", ops_path), mock.patch.object(de, "EVENTS_PATH", events_path):
                deploy_res = self.client.get("/api/events", params={"category": "DEPLOY", "limit": 5})
            self.assertEqual(deploy_res.status_code, 200)
            body = deploy_res.json()
            sources = [str(item.get("source") or "") for item in body["events"]]
            self.assertIn("ops_error", sources)
            self.assertIn("deploy_notice", sources)
            self.assertIn("오래된 운영 오류", deploy_res.text)
            self.assertEqual(body["history_summary"]["error_count"], 1)
            self.assertEqual(body["history_summary"]["deploy_count"], 12)
            self.assertLessEqual(len(body["events"]), 5)


class DashboardEventsClassifyTest(unittest.TestCase):
    def test_classify_and_tickers(self) -> None:
        from utils.dashboard_events import classify_category, extract_tickers

        self.assertEqual(classify_category("자동 매수 체결"), "BUY")
        self.assertEqual(classify_category("손절 발동"), "STOP")
        self.assertEqual(classify_category("KIS auto buy 오류(가드 Fail-safe)"), "ERROR")
        self.assertEqual(
            classify_category("[변경이력] 배포·재기동 후 적용된 변경\n분할 매도 청산 카드에 수량 표시"),
            "DEPLOY",
        )
        from utils.dashboard_events import display_category

        self.assertEqual(
            display_category("SELL", "[변경이력] 배포·재기동 후 적용된 변경\n매도 실패를 고쳤습니다"),
            "DEPLOY",
        )
        self.assertIn("005930", extract_tickers("종목 005930 매수"))

    def test_scrub_codes_and_names_filter(self) -> None:
        from utils import dashboard_events as de

        scrubbed = de.scrub_stock_codes(
            "매수 삼성전자(005930) 10주 · 참고 000660",
            {"005930": "삼성전자", "000660": "SK하이닉스"},
        )
        self.assertIn("삼성전자", scrubbed)
        self.assertIn("SK하이닉스", scrubbed)
        self.assertNotIn("005930", scrubbed)
        self.assertNotIn("000660", scrubbed)
        self.assertEqual(de.extract_names("매도 카카오(035720)"), ["카카오"])

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            with mock.patch.object(de, "EVENTS_PATH", path), mock.patch.object(
                de, "local_code_name_map", return_value={"005930": "삼성전자"}
            ):
                de.record_dashboard_event("[1] 매수 삼성전자(005930) 체결")
                events = de.load_dashboard_events(q="삼성전자", limit=10)
                self.assertEqual(len(events), 1)
                self.assertNotIn("005930", events[0]["title"])
                self.assertNotIn("005930", events[0]["body"])
                self.assertIn("삼성전자", events[0]["names"])
                self.assertNotIn("tickers", events[0])
                # 코드로 검색해도 종목명으로 변환되어 매칭
                by_code = de.load_dashboard_events(q="005930", limit=10)
                self.assertEqual(len(by_code), 1)


if __name__ == "__main__":
    unittest.main()
