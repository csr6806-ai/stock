"""Supabase 보조 DB: 비차단·배치·중복방지·시크릿 마스킹."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx


_ENV = {
    "SUPABASE_URL": "https://example.supabase.co",
    "SUPABASE_SERVICE_ROLE_KEY": "eyJservice_role_secret_value",
}


class _Resp:
    def __init__(self, status: int, text: str = "") -> None:
        self.status_code = status
        self.text = text


class _Client:
    def __init__(self, responses: list[_Resp] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict] = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if self.responses:
            return self.responses.pop(0)
        return _Resp(201)

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None


class SupabaseSyncSafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        from utils import supabase_sync as ss

        ss._reset_runtime_for_tests()
        self.tmp = tempfile.TemporaryDirectory()
        env = dict(_ENV)
        env["SUPABASE_SYNC_EVENT_KEYS_PATH"] = str(Path(self.tmp.name) / "event_keys.json")
        self.env = mock.patch.dict(os.environ, env, clear=False)
        self.env.start()

    def tearDown(self) -> None:
        from utils import supabase_sync as ss

        ss._reset_runtime_for_tests()
        self.env.stop()
        self.tmp.cleanup()

    def test_push_event_best_effort_is_nonblocking(self) -> None:
        from utils import supabase_sync as ss

        def slow(*_a, **_k):
            time.sleep(5)
            return 1, 0, ""

        with mock.patch.object(ss, "insert_events_batch", side_effect=slow):
            started = time.perf_counter()
            ss.push_event_best_effort({"ts": "t", "category": "c", "title": "x", "body": "y"})
            elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.05)

    def test_queue_overflow_drops_without_raising(self) -> None:
        from utils import supabase_sync as ss

        cfg = ss.sync_settings()
        cfg["queue_maxsize"] = 2
        cfg["flush_interval_sec"] = 30
        cfg["event_batch_size"] = 100

        def idle() -> None:
            ss._worker_stop.wait(30)

        with mock.patch.object(ss, "sync_settings", return_value=cfg), mock.patch.object(
            ss, "_worker_loop", side_effect=idle
        ):
            for i in range(6):
                ss.push_event_best_effort({"ts": str(i), "title": "t", "body": "b"})
            self.assertGreaterEqual(ss.queue_status()["dropped"], 1)

    def test_batch_reuses_one_client_and_chunks_by_50(self) -> None:
        from utils import supabase_sync as ss

        created: list[_Client] = []

        def factory(*_a, **_k):
            client = _Client()
            created.append(client)
            return client

        rows = [{"ts": str(i), "category": "buy", "title": f"t{i}", "body": "b"} for i in range(120)]
        with mock.patch.object(ss, "_client", side_effect=factory), mock.patch.object(ss.time, "sleep"):
            ok, fail, err = ss.insert_events_batch(rows, batch_size=50)
        self.assertEqual(ok, 120)
        self.assertEqual(fail, 0)
        self.assertEqual(err, "")
        self.assertEqual(len(created), 1)
        self.assertEqual(len(created[0].calls), 3)
        self.assertEqual([len(call["json"]) for call in created[0].calls], [50, 50, 20])

    def test_event_key_is_deterministic(self) -> None:
        from utils import supabase_sync as ss

        row = {"ts": "2026-12-24T10:00:00", "category": "buy", "title": "삼성", "body": "체결"}
        same = dict(row)
        changed = dict(row, body="다른 내용")
        self.assertEqual(ss._make_event_key(row), ss._make_event_key(same))
        self.assertNotEqual(ss._make_event_key(row), ss._make_event_key(changed))
        self.assertEqual(len(ss._make_event_key(row)), 24)

    def test_missing_event_key_column_falls_back(self) -> None:
        from utils import supabase_sync as ss

        client = _Client([
            _Resp(400, "PGRST204 Could not find the 'event_key' column"),
            _Resp(201),
        ])
        ok, fail, err = ss.insert_events_batch(
            [{"ts": "t", "category": "c", "title": "x", "body": "y"}],
            client=client,
            batch_size=50,
        )
        self.assertEqual((ok, fail, err), (1, 0, ""))
        self.assertEqual(len(client.calls), 2)
        self.assertIn("event_key", client.calls[0]["json"][0])
        self.assertNotIn("event_key", client.calls[1]["json"][0])
        self.assertIsNone(client.calls[1].get("params"))

    def test_retry_transient_but_stop_on_auth_error(self) -> None:
        from utils import supabase_sync as ss

        transient = _Client([_Resp(503, "busy"), _Resp(201)])
        with mock.patch.object(ss.time, "sleep") as slept:
            ok, fail, err = ss.insert_events_batch(
                [{"ts": "t", "category": "c", "title": "x", "body": "y"}],
                client=transient,
            )
        self.assertEqual((ok, fail), (1, 0))
        self.assertEqual(err, "")
        self.assertEqual(len(transient.calls), 2)
        slept.assert_called()

        denied = _Client([_Resp(401, "nope"), _Resp(201)])
        with mock.patch.object(ss.time, "sleep") as slept:
            ok, fail, err = ss.insert_events_batch(
                [{"ts": "t", "category": "c", "title": "x", "body": "y"}],
                client=denied,
                force=True,
            )
        self.assertEqual(ok, 0)
        self.assertEqual(fail, 1)
        self.assertIn("401", err)
        self.assertEqual(len(denied.calls), 1)
        slept.assert_not_called()

        forbidden = _Client([_Resp(403, "no")])
        ok, fail, err = ss.insert_events_batch(
            [{"ts": "t", "category": "c", "title": "x", "body": "y"}],
            client=forbidden,
            force=True,
        )
        self.assertEqual(len(forbidden.calls), 1)
        self.assertEqual(fail, 1)

    def test_review_dedupe_and_optional_snapshots_skip(self) -> None:
        from utils import supabase_sync as ss

        calls: list[tuple] = []

        def fake_upsert(key, payload, data_warning="", client=None, force=False):
            calls.append((key, payload))
            return True, "ok"

        def fake_review(*, days: int = 7):
            if days in (30, 60):
                raise RuntimeError("no long window")
            return {"days": days, "buy": {"total": days}, "as_of": "now", "data_warning": ""}

        with mock.patch.object(ss, "upsert_snapshot", side_effect=fake_upsert), mock.patch.object(
            ss, "insert_events_batch", return_value=(0, 0, "")
        ), mock.patch("dashboard.data_loader.load_overview", return_value={"data_warning": ""}), mock.patch(
            "dashboard.data_loader.load_positions", return_value={"data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_analytics", return_value={"data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_trade_review", side_effect=fake_review
        ), mock.patch(
            "dashboard.data_loader.load_external_accounts_analysis",
            side_effect=RuntimeError("offline"),
        ), mock.patch.object(
            ss, "_trailing_snapshot", side_effect=RuntimeError("bad log")
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events", return_value=[]
        ), mock.patch.object(ss, "_client", return_value=_Client()):
            out = ss.push_all(events_limit=5)

        review = next(payload for key, payload in calls if key == "review")
        self.assertEqual(review["default_window"], "7")
        self.assertNotIn("days", review)
        self.assertEqual(set(review["windows"]), {"1", "3", "7"})
        self.assertEqual(out.get("review"), "ok")
        self.assertTrue(str(out.get("external_accounts_all") or "").startswith("skip"))
        self.assertTrue(str(out.get("trailing_mfe_review") or "").startswith("skip"))

        calls.clear()
        with mock.patch.object(ss, "upsert_snapshot", side_effect=fake_upsert), mock.patch(
            "dashboard.data_loader.load_external_accounts_analysis",
            return_value={"account": "all", "data_warning": ""},
        ), mock.patch.object(
            ss,
            "_trailing_snapshot",
            return_value={"count": 1, "records": [], "summary": {}, "data_warning": ""},
        ), mock.patch.object(ss, "_client", return_value=_Client()):
            ext = ss.push_external_snapshots()
        keys = {key for key, _payload in calls}
        self.assertEqual(
            keys,
            {"external_accounts_all", "external_accounts_삼증", "external_accounts_한투", "trailing_mfe_review"},
        )
        self.assertEqual(ext.get("trailing_mfe_review"), "ok")

    def test_service_role_key_not_in_errors(self) -> None:
        from utils import supabase_sync as ss

        secret = _ENV["SUPABASE_SERVICE_ROLE_KEY"]

        class Boom(_Client):
            def request(self, method, url, **kwargs):
                raise RuntimeError(f"boom {secret}")

        ok, fail, err = ss.insert_events_batch(
            [{"ts": "t", "category": "c", "title": "x", "body": "y"}],
            client=Boom(),
        )
        self.assertEqual(ok, 0)
        self.assertNotIn(secret, err)
        self.assertIn("***", err)


if __name__ == "__main__":
    unittest.main()
