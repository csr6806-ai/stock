"""utils.supabase_sync 설정·해시 스킵·이벤트 축소 점검 (네트워크 없이)."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class _OkResponse:
    status_code = 201
    text = ""


class _FakeClient:
    def __init__(self) -> None:
        self.posts: list[dict] = []

    def request(self, method, url, headers=None, json=None, params=None):
        self.posts.append({"method": method, "url": url, "json": json, "params": params})
        return _OkResponse()

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class SupabaseSyncConfigTest(unittest.TestCase):
    def test_not_configured_by_default(self) -> None:
        from utils import supabase_sync as ss

        with mock.patch.dict(os.environ, {}, clear=True):
            # config.config 가 있어도 YOUR_ 플레이스홀더면 false
            self.assertFalse(ss.is_configured() and not ss.supabase_url())

    def test_configured_when_env_set(self) -> None:
        from utils import supabase_sync as ss

        env = {
            "SUPABASE_URL": "https://abc.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "eyJservice_role_test",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertTrue(ss.is_configured())
            self.assertEqual(ss.supabase_url(), "https://abc.supabase.co")

    def test_missing_env_returns_unconfigured_without_raise(self) -> None:
        from utils import supabase_sync as ss

        with mock.patch.object(ss, "is_configured", return_value=False):
            out = ss.push_all()
            self.assertIn("error", out)
            self.assertIn("SUPABASE", out["error"])
            status_rc = ss.main(["status"])
            self.assertEqual(status_rc, 0)


class SupabaseSyncLeanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.hash_path = Path(self.tmp.name) / "hashes.json"
        self.event_key_path = Path(self.tmp.name) / "event_keys.json"
        self.env = {
            "SUPABASE_URL": "https://abc.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "eyJservice_role_secret_value",
            "SUPABASE_SYNC_HASH_PATH": str(self.hash_path),
            "SUPABASE_SYNC_EVENT_KEYS_PATH": str(self.event_key_path),
            "SIGNAL_TAG_CACHE_PATH": str(Path(self.tmp.name) / "signal_tags_cache.json"),
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _push_once(self, ss, client: _FakeClient, payload: dict) -> dict:
        with mock.patch.object(ss, "is_configured", return_value=True), mock.patch.object(
            ss, "_client", return_value=client
        ), mock.patch(
            "dashboard.data_loader.load_overview", return_value=payload
        ), mock.patch(
            "dashboard.data_loader.load_positions", return_value={"positions": [], "data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_analytics", return_value={"days": 30, "data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_trade_review",
            return_value={"days": 7, "data_warning": "", "buy": {"records": []}},
        ), mock.patch(
            "dashboard.data_loader.load_external_accounts_analysis",
            side_effect=RuntimeError("skip"),
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events", return_value=[]
        ), mock.patch.object(
            ss, "_trailing_snapshot", return_value=None
        ):
            return ss.push_all(events_limit=5)

    def test_second_identical_snapshot_skips_upload(self) -> None:
        from utils import supabase_sync as ss

        payload = {
            "buys_today": 1,
            "as_of": "2026-12-31T10:00:00+09:00",
            "memory": {"mem_available_mb": 400},
            "data_warning": "",
        }
        client = _FakeClient()
        with mock.patch.dict(os.environ, self.env, clear=False):
            first = self._push_once(ss, client, payload)
            posts_after_first = len(client.posts)
            payload2 = dict(payload)
            payload2["as_of"] = "2026-12-31T10:00:04+09:00"
            payload2["memory"] = {"mem_available_mb": 380}
            second = self._push_once(ss, client, payload2)
        self.assertEqual(first.get("overview"), "ok")
        self.assertEqual(second.get("overview"), "skip: unchanged")
        self.assertEqual(len(client.posts), posts_after_first)
        saved = json.loads(self.hash_path.read_text(encoding="utf-8"))
        self.assertIn("overview", saved)

    def test_force_bypasses_hash_cache(self) -> None:
        from utils import supabase_sync as ss

        payload = {"buys_today": 2, "as_of": "2026-12-31T11:00:00+09:00", "data_warning": ""}
        client = _FakeClient()
        with mock.patch.dict(os.environ, self.env, clear=False):
            self._push_once(ss, client, payload)
            before = len(client.posts)
            with mock.patch.object(ss, "is_configured", return_value=True), mock.patch.object(
                ss, "_client", return_value=client
            ), mock.patch(
                "dashboard.data_loader.load_overview", return_value=payload
            ), mock.patch(
                "dashboard.data_loader.load_positions", return_value={"positions": [], "data_warning": ""}
            ), mock.patch(
                "dashboard.data_loader.load_analytics", return_value={"days": 30, "data_warning": ""}
            ), mock.patch(
                "dashboard.data_loader.load_trade_review",
                return_value={"days": 7, "data_warning": "", "buy": {"records": []}},
            ), mock.patch(
                "dashboard.data_loader.load_external_accounts_analysis",
                side_effect=RuntimeError("skip"),
            ), mock.patch(
                "utils.dashboard_events.load_dashboard_events", return_value=[]
            ), mock.patch.object(
                ss, "_trailing_snapshot", return_value=None
            ):
                forced = ss.push_all(events_limit=5, force=True)
        self.assertEqual(forced.get("overview"), "ok")
        self.assertGreater(len(client.posts), before)

    def test_cli_force_flag_reaches_push_all(self) -> None:
        from utils import supabase_sync as ss

        with mock.patch.object(ss, "push_all", return_value={"overview": "ok"}) as pushed, mock.patch.object(
            ss, "flush_event_queue", return_value=True
        ):
            rc = ss.main(["push", "--force"])
        self.assertEqual(rc, 0)
        pushed.assert_called_once()
        self.assertTrue(pushed.call_args.kwargs.get("force"))

    def test_event_payload_trims_and_drops_empty_meta(self) -> None:
        from utils import supabase_sync as ss

        row = {
            "ts": "2026-12-31T12:00:00+09:00",
            "category": "BUY",
            "title": "가" * 240,
            "body": "나" * 2100,
            "code": "005930",
            "note": "",
            "extra": None,
            "empty_list": [],
        }
        payload = ss._event_payload(row, include_key=True)
        self.assertEqual(len(payload["title"]), 200)
        self.assertTrue(payload["title"].endswith("…"))
        self.assertEqual(len(payload["body"]), 800)
        self.assertTrue(payload["body"].endswith("…"))
        self.assertEqual(payload["meta"], {})
        self.assertTrue(payload["event_key"])

    def test_already_synced_event_is_not_posted_again(self) -> None:
        from utils import supabase_sync as ss

        row = {
            "ts": "2026-12-31T12:00:00+09:00",
            "category": "BUY",
            "title": "삼성전자 매수",
            "body": "1주",
        }
        client = _FakeClient()
        with mock.patch.dict(os.environ, self.env, clear=False), mock.patch.object(
            ss, "is_configured", return_value=True
        ):
            first = ss.insert_events_batch([row], client=client, batch_size=1)
            second = ss.insert_events_batch([row], client=client, batch_size=1)
            forced = ss.insert_events_batch([row], client=client, batch_size=1, force=True)
        self.assertEqual(first[0], 1)
        self.assertEqual(second, (0, 0, ""))
        self.assertEqual(forced[0], 1)
        self.assertEqual(len(client.posts), 2)

    def test_review_snapshot_drops_unused_detail(self) -> None:
        from utils import supabase_sync as ss

        slim = ss._lean_review_window(
            {
                "days": 7,
                "buy": {"total": 1, "records": [{"name": "삼성전자"}]},
                "summary_lines": ["요약"],
                "closed_trades": [{"name": "삼성전자", "pnl": 1000}],
                "hold_review": {"rows": [{"name": "삼성전자"}]},
                "lessons": ["긴 교훈"],
                "guide": "안내",
                "warning_labels": ["경고"],
                "data_warning": "",
            }
        )
        self.assertEqual(slim["buy"]["total"], 1)
        self.assertEqual(slim["summary_lines"], ["요약"])
        self.assertNotIn("closed_trades", slim)
        self.assertNotIn("hold_review", slim)
        self.assertNotIn("lessons", slim)
        self.assertNotIn("guide", slim)
        self.assertNotIn("warning_labels", slim)

    def test_review_snapshot_clips_long_detail(self) -> None:
        from utils import supabase_sync as ss

        window = {
            "buy": {
                "total": 1,
                "records": [{"name": "삼성전자", "detail": "가" * 500, "reason_detail": "나" * 20}],
            },
            "sell": {"total": 0, "records": []},
            "deferred": {"total": 0, "records": []},
        }
        clipped = ss._clip_review_records(window, limit=400)
        row = clipped["buy"]["records"][0]
        self.assertEqual(len(row["detail"]), 400)
        self.assertTrue(row["detail"].endswith("…"))
        self.assertEqual(row["reason_detail"], "나" * 20)
        self.assertEqual(clipped["buy"]["total"], 1)

    def test_review_snapshot_keeps_table_record_fields(self) -> None:
        from utils import supabase_sync as ss

        window = {
            "buy": {
                "total": 1,
                "records": [
                    {
                        "name": "삼성전자",
                        "detail": "추격",
                        "chase_pct": 1.2,
                        "action": "buy",
                        "plan_ref_price": 70000,
                        "close_price": 71000,
                    }
                ],
            },
            "sell": {"total": 0, "records": []},
            "deferred": {"total": 0, "records": []},
        }
        slim = ss._slim_review_records(window)
        row = slim["buy"]["records"][0]
        self.assertEqual(row["name"], "삼성전자")
        self.assertEqual(row["chase_pct"], 1.2)
        self.assertNotIn("action", row)
        self.assertNotIn("plan_ref_price", row)
        self.assertNotIn("close_price", row)
        self.assertEqual(slim["buy"]["total"], 1)

    def test_review_snapshot_caps_records_but_keeps_total(self) -> None:
        from utils import supabase_sync as ss

        window = {
            "buy": {"total": 120, "records": [{"name": str(i)} for i in range(120)]},
            "sell": {"total": 2, "records": [{"name": "a"}, {"name": "b"}]},
            "deferred": {"total": 0, "records": []},
        }
        capped = ss._cap_review_window(window, limit=80)
        self.assertEqual(capped["buy"]["total"], 120)
        self.assertEqual(len(capped["buy"]["records"]), 80)
        self.assertEqual(capped["buy"]["records"][0]["name"], "0")
        self.assertEqual(len(capped["sell"]["records"]), 2)

    def test_review_snapshot_clips_summary_lines(self) -> None:
        from utils import supabase_sync as ss

        window = {
            "summary_lines": ["가" * 300] + [f"줄 {i}" for i in range(40)],
            "buy": {"total": 1, "records": []},
        }
        clipped = ss._clip_review_summary(window, max_lines=30, line_limit=240)
        self.assertEqual(len(clipped["summary_lines"]), 30)
        self.assertEqual(len(clipped["summary_lines"][0]), 240)
        self.assertTrue(clipped["summary_lines"][0].endswith("…"))
        self.assertEqual(clipped["summary_lines"][1], "줄 0")
        self.assertEqual(clipped["buy"]["total"], 1)
        short = ss._clip_review_summary({"summary_lines": ["짧은 요약"]})
        self.assertEqual(short["summary_lines"], ["짧은 요약"])

    def test_prune_runs_once_per_day(self) -> None:
        from utils import supabase_sync as ss

        calls: list[str] = []

        def fake_request(method, path, **_kwargs):
            calls.append(path)
            return True, "ok", 200

        with mock.patch.dict(os.environ, self.env, clear=False), mock.patch.object(
            ss, "is_configured", return_value=True
        ), mock.patch.object(ss, "_request", side_effect=fake_request):
            first = ss.prune_old_records_if_due(today="2026-12-31")
            second = ss.prune_old_records_if_due(today="2026-12-31")
        self.assertEqual(first, "ok")
        self.assertEqual(second, "skip: already")
        self.assertEqual(calls, ["rpc/prune_old_records"])

    def test_snapshot_loop_stays_off_when_unconfigured(self) -> None:
        from utils import supabase_sync as ss

        ss._reset_runtime_for_tests()
        with mock.patch.object(ss, "is_configured", return_value=False):
            self.assertFalse(ss.start_snapshot_sync_loop())
        self.assertIsNone(ss._snapshot_thread)

    def test_snapshot_loop_pushes_when_configured(self) -> None:
        from utils import supabase_sync as ss

        ss._reset_runtime_for_tests()
        calls: list[int] = []

        def fake_push(**_kwargs):
            calls.append(1)
            return {"overview": "skip: unchanged"}

        with mock.patch.object(ss, "is_configured", return_value=True), mock.patch.object(
            ss, "sync_settings", return_value={"enabled": True, "snapshot_push_interval_sec": 5}
        ), mock.patch.object(ss, "push_all", side_effect=fake_push):
            self.assertTrue(ss.start_snapshot_sync_loop())
            deadline = __import__("time").time() + 2
            while not calls and __import__("time").time() < deadline:
                __import__("time").sleep(0.05)
            ss._reset_runtime_for_tests()
        self.assertGreaterEqual(len(calls), 1)

    def test_overview_snapshot_keeps_screen_fields_only(self) -> None:
        from utils import supabase_sync as ss

        slim = ss._lean_overview(
            {
                "bot": {"active": "active", "uptime_sec": 12, "detail": "ok"},
                "dashboard_service": {"active": "active"},
                "memory": {
                    "mem_available_mb": 100,
                    "mem_total_mb": 200,
                    "swap_total_mb": 10,
                },
                "active_stop_count": 2,
                "gap_waiting": 1,
                "last_heartbeat": "2026-12-31T12:00:00+09:00",
                "buys_today": 1,
                "sells_today": 2,
                "guard_blocks_today": 3,
                "latest_briefing": "브리핑",
                "warning_labels": ["경고"],
                "as_of": "2026-12-31T12:00:00+09:00",
                "data_warning": "",
            }
        )
        self.assertEqual(slim["bot"], {"active": "active"})
        self.assertEqual(slim["memory"], {"mem_available_mb": 100, "mem_total_mb": 200})
        self.assertEqual(slim["latest_briefing"], "브리핑")
        self.assertNotIn("dashboard_service", slim)
        self.assertNotIn("gap_waiting", slim)
        self.assertNotIn("last_heartbeat", slim)
        self.assertNotIn("warning_labels", slim)

    def test_positions_snapshot_keeps_table_fields_only(self) -> None:
        from utils import supabase_sync as ss

        slim = ss._lean_positions(
            {
                "positions": [
                    {
                        "name": "삼성전자",
                        "pnl_pct": 1.2,
                        "stage": 1,
                        "status": "held",
                        "qty": 3,
                        "entry_price": 70000,
                        "stop_price": 68000,
                        "atr_pct": 2.1,
                    }
                ],
                "active_stop_count": 1,
                "gap_waiting": 0,
                "warning_labels": ["경고"],
                "data_warning": "",
                "as_of": "2026-12-31T12:00:00+09:00",
            }
        )
        self.assertEqual(
            slim["positions"],
            [{"name": "삼성전자", "pnl_pct": 1.2, "stage": 1, "status": "held"}],
        )
        self.assertEqual(slim["data_warning"], "")
        self.assertNotIn("active_stop_count", slim)
        self.assertNotIn("warning_labels", slim)

    def test_analytics_snapshot_drops_unused_detail(self) -> None:
        from utils import supabase_sync as ss

        slim = ss._lean_analytics(
            {
                "n_trips": 2,
                "win_rate": 0.5,
                "total_pnl": 100,
                "daily_pnl": [{"date": "2026-12-31", "pnl": 100}],
                "exit_details": [{"name": "삼성전자"}],
                "guard_events": [{"body": "긴 본문"}],
                "guard_reasons": [
                    {"reason": f"가드{i}", "count": 1, "sample_body": "상세"} for i in range(12)
                ],
                "payoff": 1.2,
                "profit_factor": 1.4,
                "liquidation_reasons": [{"reason": "손절"}],
                "guard_skips": [{"reason": "스킵"}],
                "mode_trip_counts": {"paper": 2},
                "warning_labels": ["경고"],
                "mode_labels": {"paper": "모의"},
                "data_warning": "",
            }
        )
        self.assertEqual(slim["n_trips"], 2)
        self.assertEqual(slim["win_rate"], 0.5)
        self.assertNotIn("exit_details", slim)
        self.assertNotIn("guard_events", slim)
        self.assertNotIn("payoff", slim)
        self.assertNotIn("liquidation_reasons", slim)
        self.assertNotIn("guard_skips", slim)
        self.assertEqual(len(slim["guard_reasons"]), 10)
        self.assertEqual(slim["guard_reasons"][0], {"reason": "가드0", "count": 1})

    def test_service_role_key_is_redacted(self) -> None:
        from utils import supabase_sync as ss

        secret = "eyJservice_role_secret_value"
        with mock.patch.dict(os.environ, self.env, clear=False):
            redacted = ss._redact(f"401: bad key {secret}")
        self.assertNotIn(secret, redacted)
        self.assertIn("***", redacted)

    def test_us_sectors_and_signal_tags_hash_skip(self) -> None:
        from utils import supabase_sync as ss

        sectors = {
            "as_of": "2026-12-31 09:30:00",
            "count": 1,
            "sectors": [{"sector_code": "IT_AI_GPU", "us_return_pct": 1.2}],
            "data_warning": "",
        }
        tags = {
            "as_of": "2026-12-31 09:30:00",
            "days": 30,
            "tags": [{"tag": "RISK_OFF", "type": "DEFENSE", "count": 0}],
            "data_warning": "",
        }
        client = _FakeClient()
        with mock.patch.dict(os.environ, self.env, clear=False), mock.patch.object(
            ss, "is_configured", return_value=True
        ), mock.patch.object(ss, "_client", return_value=client), mock.patch(
            "dashboard.data_loader.load_overview", return_value={"data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_positions", return_value={"positions": [], "data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_analytics", return_value={"days": 30, "data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_trade_review",
            return_value={"days": 7, "data_warning": "", "buy": {"records": []}},
        ), mock.patch(
            "dashboard.data_loader.load_external_accounts_analysis",
            side_effect=RuntimeError("skip"),
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events", return_value=[]
        ), mock.patch.object(
            ss, "_trailing_snapshot", return_value=None
        ), mock.patch(
            "overseas.sector_map.heatmap_snapshot", return_value=sectors
        ), mock.patch(
            "trading.trade_review.signal_tag_metrics", return_value=tags
        ):
            first = ss.push_all(events_limit=5)
            second = ss.push_all(events_limit=5)
        self.assertEqual(first.get("us_sectors"), "ok")
        self.assertEqual(first.get("signal_tags"), "ok")
        self.assertEqual(second.get("us_sectors"), "skip: unchanged")
        self.assertEqual(second.get("signal_tags"), "skip: unchanged")
        keys = [((post.get("json") or {}).get("key")) for post in client.posts]
        self.assertIn("us_sectors", keys)
        self.assertIn("signal_tags", keys)

    def test_signal_tags_reuse_cache_until_force(self) -> None:
        from utils import supabase_sync as ss

        calls = {"n": 0}
        tags = {
            "as_of": "2026-12-31 09:30:00",
            "days": 30,
            "tags": [{"tag": "RISK_OFF", "type": "DEFENSE", "count": 0}],
            "data_warning": "",
        }

        def _metrics(days: int = 30, **_kwargs):
            calls["n"] += 1
            return dict(tags)

        client = _FakeClient()
        with mock.patch.dict(os.environ, self.env, clear=False), mock.patch.object(
            ss, "is_configured", return_value=True
        ), mock.patch.object(ss, "_client", return_value=client), mock.patch(
            "dashboard.data_loader.load_overview", return_value={"data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_positions", return_value={"positions": [], "data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_analytics", return_value={"days": 30, "data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_trade_review",
            return_value={"days": 7, "data_warning": "", "buy": {"records": []}},
        ), mock.patch(
            "dashboard.data_loader.load_external_accounts_analysis",
            side_effect=RuntimeError("skip"),
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events", return_value=[]
        ), mock.patch.object(
            ss, "_trailing_snapshot", return_value=None
        ), mock.patch(
            "overseas.sector_map.heatmap_snapshot",
            return_value={"as_of": "2026-12-31", "count": 0, "sectors": [], "data_warning": ""},
        ), mock.patch(
            "utils.supabase_sync.signal_tag_source_stamp", return_value="same-stamp"
        ), mock.patch(
            "trading.trade_review.signal_tag_metrics", side_effect=_metrics
        ):
            ss.push_all(events_limit=5)
            ss.push_all(events_limit=5)
            self.assertEqual(calls["n"], 1)
            ss.push_all(events_limit=5, force=True)
            self.assertEqual(calls["n"], 2)


if __name__ == "__main__":
    unittest.main()

