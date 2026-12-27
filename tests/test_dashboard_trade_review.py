"""Trade review snapshot for web dashboard.
python -m pytest tests/test_dashboard_trade_review.py -q
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TradeReviewSnapshotTest(unittest.TestCase):
    def test_load_trade_review_strips_codes_and_aggregates(self) -> None:
        from dashboard import data_loader as loader

        buy_rows = [
            {
                "at": "2026-12-17T10:00:00",
                "date": "2026-12-17",
                "status": "cancelled_rr",
                "code": "005930",
                "name": "삼성전자",
                "chase_pct": 1.2,
                "effective_rr": 0.8,
                "blocked_notional": 500000,
                "detail": "R:R below floor",
            },
            {
                "at": "2026-12-17T10:05:00",
                "date": "2026-12-17",
                "status": "amended",
                "code": "000660",
                "name": "SK하이닉스",
                "chase_pct": 0.4,
                "effective_rr": 1.5,
                "detail": "chase ok",
            },
        ]
        sell_rows = [
            {
                "at": "2026-12-17T11:00:00",
                "date": "2026-12-17",
                "status": "reordered",
                "code": "035720",
                "name": "카카오",
                "qty": 3,
                "steps": 1,
                "detail": "market remake",
            }
        ]
        defer_rows = [
            {
                "at": "2026-12-17T12:00:00",
                "date": "2026-12-17",
                "status": "invalidated_rebound",
                "code": "005380",
                "name": "현대차",
                "close_vs_plan_pct": 1.5,
            },
            {
                "at": "2026-12-17T12:10:00",
                "date": "2026-12-17",
                "status": "budget_deferred",
                "code": "066570",
                "name": "LG전자",
                "close_vs_plan_pct": -0.8,
                "priority": "P2_REBALANCE",
                "reason": "rebalance",
                "detail": "budget used=30.0/35% need=8.5%",
                "budget_blocked_krw": 2500000,
            },
        ]

        class _Trip:
            name = "테스트전자"
            exit_time = __import__("datetime").datetime(2026, 12, 17, 14, 0)
            exit_category = "자동 청산 · 손절가 이탈"
            exit_reason = "손절가 이탈 · MFE 1.2"
            pnl_pct = -1.5
            pnl = -15000
            hold_days = 2.0

        class _Review:
            trips = [_Trip()]

        with mock.patch(
            "trading.buy_followup.load_buy_followup_outcomes",
            return_value=buy_rows,
        ), mock.patch(
            "trading.sell_followup.load_sell_followup_outcomes",
            return_value=sell_rows,
        ), mock.patch(
            "trading.deferred_sell.load_defer_outcomes",
            return_value=defer_rows,
        ), mock.patch(
            "trading.trade_review.review_trades",
            return_value=_Review(),
        ):
            snap = loader.load_trade_review(days=7)

        self.assertEqual(snap["buy"]["total"], 2)
        self.assertEqual(snap["buy"]["cancelled"], 1)
        self.assertEqual(snap["buy"]["amended"], 1)
        self.assertEqual(snap["sell"]["reordered"], 1)
        self.assertEqual(snap["deferred"]["invalidated_rebound"], 1)
        self.assertEqual(snap["deferred"]["budget_deferred"], 1)
        self.assertTrue(snap.get("guide"))
        self.assertTrue(snap.get("lessons"))
        self.assertEqual(len(snap.get("closed_trades") or []), 1)
        self.assertEqual(snap["closed_trades"][0]["name"], "테스트전자")
        self.assertIn("next_action", snap["closed_trades"][0])
        buy_recs = snap["buy"]["records"]
        self.assertTrue(any(r.get("next_action") for r in buy_recs))
        defer_recs = snap["deferred"]["records"]
        budget = next(r for r in defer_recs if r.get("status") == "budget_deferred")
        self.assertEqual(budget.get("status_label"), "매도한도 초과 보류")
        self.assertIn("예수금 부족이 아닙니다", budget.get("reason_detail") or "")
        self.assertIn("매도 비중 상한", budget.get("next_action") or "")
        self.assertIn("2,500,000", budget.get("reason_detail") or "")
        blob = json.dumps(snap, ensure_ascii=False)
        self.assertNotIn("005930", blob)
        self.assertNotIn("000660", blob)
        self.assertNotIn("035720", blob)
        self.assertNotIn("066570", blob)
        self.assertIn("삼성전자", blob)
        self.assertIn("LG전자", blob)
        self.assertTrue(any("매수 추격" in line for line in snap.get("summary_lines") or []))

    def test_api_review_requires_auth_and_returns_json(self) -> None:
        from dashboard import auth
        from fastapi.testclient import TestClient
        from dashboard.app import app

        username = "dashuser"
        password = "correct-horse-battery"
        pw_hash = auth.hash_password(password)
        with mock.patch.dict(
            "os.environ",
            {
                "DASHBOARD_USERNAME": username,
                "DASHBOARD_PASSWORD_HASH": pw_hash,
                "DASHBOARD_SECRET_KEY": "test-secret-key-not-for-prod",
            },
            clear=False,
        ):
            auth._fail_log.clear()
            client = TestClient(app)
            denied = client.get("/api/review")
            self.assertEqual(denied.status_code, 401)
            client.post(
                "/login",
                data={"username": username, "password": password},
                follow_redirects=False,
            )
            with mock.patch(
                "dashboard.data_loader.load_trade_review",
                return_value={"days": 7, "buy": {"total": 0, "records": []}, "sell": {}, "deferred": {}},
            ):
                ok = client.get("/api/review?days=7")
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json().get("days"), 7)

            with mock.patch(
                "dashboard.data_loader.load_trade_review",
                return_value={"days": 1, "buy": {"total": 0, "records": []}, "sell": {}, "deferred": {}},
            ) as load_mock:
                ok1 = client.get("/api/review?days=1")
            self.assertEqual(ok1.status_code, 200)
            self.assertEqual(ok1.json().get("days"), 1)
            load_mock.assert_called_once_with(days=1)

    def test_load_trade_review_honors_days_arg(self) -> None:
        from dashboard import data_loader as loader

        class _EmptyReview:
            trips = []

        with mock.patch(
            "trading.trade_review.summarize_buy_followup_outcomes",
            return_value={"total": 0, "records": []},
        ) as buy_sum, mock.patch(
            "trading.trade_review.summarize_sell_followup_outcomes",
            return_value={"total": 0, "records": []},
        ) as sell_sum, mock.patch(
            "trading.trade_review.summarize_deferred_sell_outcomes",
            return_value={"total": 0, "records": []},
        ) as defer_sum, mock.patch(
            "trading.trade_review.format_followup_review_block",
            return_value=[],
        ), mock.patch(
            "trading.trade_review.format_deferred_sell_review_block",
            return_value=[],
        ), mock.patch(
            "trading.trade_review.review_trades",
            return_value=_EmptyReview(),
        ):
            snap = loader.load_trade_review(days=3)

        self.assertEqual(snap["days"], 3)
        buy_sum.assert_called_once_with(days=3)
        sell_sum.assert_called_once_with(days=3)
        defer_sum.assert_called_once_with(days=3)

    def test_load_trade_review_allows_60_days(self) -> None:
        from dashboard import data_loader as loader

        class _EmptyReview:
            trips = []

        with mock.patch(
            "trading.trade_review.summarize_buy_followup_outcomes",
            return_value={"total": 0, "records": []},
        ) as buy_sum, mock.patch(
            "trading.trade_review.summarize_sell_followup_outcomes",
            return_value={"total": 0, "records": []},
        ), mock.patch(
            "trading.trade_review.summarize_deferred_sell_outcomes",
            return_value={"total": 0, "records": []},
        ), mock.patch(
            "trading.trade_review.format_followup_review_block",
            return_value=[],
        ), mock.patch(
            "trading.trade_review.format_deferred_sell_review_block",
            return_value=[],
        ), mock.patch(
            "trading.trade_review.review_trades",
            return_value=_EmptyReview(),
        ):
            snap = loader.load_trade_review(days=60)
            capped = loader.load_trade_review(days=90)

        self.assertEqual(snap["days"], 60)
        self.assertEqual(capped["days"], 60)
        buy_sum.assert_any_call(days=60)

    def test_supabase_push_includes_review_windows(self) -> None:
        from utils import supabase_sync

        calls: list[tuple] = []

        def fake_upsert(key, payload, data_warning="", client=None):
            calls.append((key, payload, data_warning))
            return True, "ok"

        empty = {
            "days": 7,
            "buy": {"total": 0, "records": []},
            "sell": {"total": 0, "records": []},
            "deferred": {"total": 0, "records": []},
            "summary_lines": [],
            "data_warning": "",
            "as_of": "2026-12-17T00:00:00+09:00",
        }

        def fake_review(*, days: int = 7):
            out = dict(empty)
            out["days"] = days
            out["buy"] = {"total": days, "records": []}
            return out

        with mock.patch.object(supabase_sync, "is_configured", return_value=True), mock.patch.object(
            supabase_sync, "upsert_snapshot", side_effect=fake_upsert
        ), mock.patch.object(
            supabase_sync, "insert_events_batch", return_value=(0, 0, "")
        ), mock.patch(
            "dashboard.data_loader.load_overview", return_value={"data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_positions", return_value={"data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_analytics", return_value={"data_warning": ""}
        ), mock.patch(
            "dashboard.data_loader.load_trade_review", side_effect=fake_review
        ), mock.patch(
            "dashboard.data_loader.load_external_accounts_analysis",
            side_effect=RuntimeError("skip"),
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events", return_value=[]
        ), mock.patch.object(
            supabase_sync, "_trailing_snapshot", return_value=None
        ):
            out = supabase_sync.push_all(events_limit=10)

        self.assertEqual(out.get("review"), "ok")
        review_calls = [c for c in calls if c[0] == "review"]
        self.assertEqual(len(review_calls), 1)
        payload = review_calls[0][1]
        self.assertEqual(payload.get("default_window"), "7")
        self.assertIn("windows", payload)
        self.assertEqual(set(payload["windows"].keys()), {"1", "3", "7", "30", "60"})
        self.assertEqual(payload["windows"]["1"]["days"], 1)
        self.assertEqual(payload["windows"]["3"]["buy"]["total"], 3)
        self.assertNotIn("days", payload)


    def test_load_analytics_exit_details(self) -> None:
        from dashboard import data_loader as loader
        from datetime import datetime

        class _Trip:
            name = "청산종목"
            entry_time = datetime(2026, 12, 16, 10, 0)
            exit_time = datetime(2026, 12, 17, 15, 0)
            exit_category = "자동 청산 · 1차 익절"
            exit_reason = "1차 익절 · MFE 3.0 · MAE -1.2 · 목표가 도달"
            entry_reason = "돌파 매수"
            entry_strategy = "watch_breakout"
            exit_strategy = "auto_stop"
            sector_name = "반도체"
            mfe_pct = 3.0
            mae_pct = -1.2
            pnl_pct = 2.4
            hold_days = 1.5
            pnl = 120000
            qty = 10
            entry_price = 10000
            exit_price = 10240

        class _Stats:
            n = 1
            win_rate = 100.0
            payoff = 2.0
            profit_factor = 2.0
            total_pnl = 120000
            avg_pct = 2.4

        class _Review:
            trips = [_Trip()]

        class _Empty:
            trips = []

        def _review(*, days=7, mode_tag=None, journal=None):
            return _Review() if mode_tag == "real" else _Empty()

        with mock.patch(
            "trading.trade_review.review_trades",
            side_effect=_review,
        ), mock.patch(
            "trading.trade_review.trip_stats",
            return_value=_Stats(),
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events",
            return_value=[
                {"title": "매수 스킵 · R:R", "body": "가드 차단", "category": "BUY"},
            ],
        ):
            snap = loader.load_analytics(days=7)

        self.assertEqual(snap["n_trips"], 1)
        self.assertEqual(len(snap.get("daily_pnl") or []), 1)
        self.assertEqual(snap["daily_pnl"][0]["date"], "2026-12-17")
        self.assertEqual(snap["mode_trip_counts"]["real"], 1)
        self.assertEqual(snap["mode_trip_counts"]["paper"], 0)
        self.assertTrue(snap.get("exit_details"))
        detail = snap["exit_details"][0]
        self.assertEqual(detail["name"], "청산종목")
        self.assertEqual(detail["result"], "profit")
        self.assertIn("next_action", detail)
        self.assertIn("목표가 도달", detail.get("exit_reason_full") or "")
        self.assertEqual(detail.get("mfe_pct"), 3.0)
        self.assertEqual(detail.get("mae_pct"), -1.2)
        self.assertEqual(detail.get("sector_name"), "반도체")
        self.assertTrue(any(r.get("kind") == "liquidation" for r in snap.get("liquidation_reasons") or []))
        self.assertTrue(any(r.get("kind") == "guard" for r in snap.get("guard_skips") or []))
        self.assertTrue(
            any(
                "R:R" in f"{r.get('reason') or ''} {r.get('sample_body') or ''}"
                for r in snap.get("guard_skips") or []
            )
        )
        self.assertTrue(snap.get("guard_events"))
        self.assertIn("가드 차단", (snap["guard_events"][0].get("body") or ""))
        blob = json.dumps(snap, ensure_ascii=False)
        self.assertNotIn("005930", blob)

    def test_review_records_are_not_capped_below_total(self) -> None:
        from dashboard import data_loader as loader

        defer_rows = [
            {
                "at": f"2026-12-17T10:{i:02d}:00",
                "date": "2026-12-17",
                "status": "executed",
                "name": f"종목{i}",
                "detail": "유예 후 실행",
            }
            for i in range(31)
        ]
        with mock.patch(
            "trading.trade_review.summarize_buy_followup_outcomes",
            return_value={"total": 0, "records": []},
        ), mock.patch(
            "trading.trade_review.summarize_sell_followup_outcomes",
            return_value={"total": 0, "records": []},
        ), mock.patch(
            "trading.trade_review.summarize_deferred_sell_outcomes",
            return_value={"total": 31, "executed": 31, "records": defer_rows},
        ), mock.patch(
            "trading.trade_review.review_trades",
            return_value=type("R", (), {"trips": []})(),
        ):
            snap = loader.load_trade_review(days=7)
        self.assertEqual(snap["deferred"]["total"], 31)
        self.assertEqual(len(snap["deferred"]["records"]), 31)

    def test_analytics_empty_trips_are_not_a_warning(self) -> None:
        from dashboard import data_loader as loader

        class _Empty:
            trips = []

        with mock.patch(
            "trading.trade_review.review_trades",
            return_value=_Empty(),
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events",
            return_value=[],
        ):
            snap = loader.load_analytics(days=7)
        self.assertEqual(snap["n_trips"], 0)
        self.assertFalse(any("empty_trips" in str(item) for item in (snap.get("warnings") or [])))
        self.assertNotIn("daily_pnl:empty_trips", str(snap.get("data_warning") or ""))
        self.assertFalse(any("완료된 매매 기록 없음" in str(item) for item in (snap.get("warning_labels") or [])))

    def test_defer_reason_detail_uses_korean_labels(self) -> None:
        from dashboard.data_loader import defer_reason_detail

        text = defer_reason_detail(
            {
                "status": "executed",
                "reason": "trailing",
                "detail": "드리프트 +0.00% 허용",
                "priority": "P1_NORMAL",
                "close_vs_plan_pct": 0.0,
            }
        )
        self.assertIn("추적 손절", text)
        self.assertIn("일반 매도", text)
        self.assertNotIn("trailing", text)
        self.assertNotIn("P1_NORMAL", text)

    def test_load_trade_review_drops_nan_and_keeps_other_sections(self) -> None:
        from dashboard import data_loader as loader
        from starlette.responses import JSONResponse

        buy_raw = {
            "total": 1,
            "amended": 0,
            "cancelled": 1,
            "filled": 0,
            "exhausted": 0,
            "avg_chase_pct": float("nan"),
            "records": [
                {
                    "at": "2026-12-25T02:15:33",
                    "date": "2026-12-25",
                    "status": "cancelled_rr",
                    "name": "한싹",
                    "chase_pct": float("nan"),
                    "effective_rr": 0.87,
                    "detail": "실질R:R 부족",
                }
            ],
        }
        defer_raw = {
            "total": 1,
            "executed": 1,
            "escalated_sell": 0,
            "invalidated_rebound": 0,
            "budget_deferred": 0,
            "records": [
                {
                    "at": "2026-12-25T02:15:52",
                    "date": "2026-12-25",
                    "status": "executed",
                    "name": "삼성전자",
                    "close_vs_plan_pct": 0.0,
                    "detail": "드리프트",
                    "reason": "trailing",
                    "priority": "P1_NORMAL",
                }
            ],
        }

        class _Empty:
            trips = []

        with mock.patch(
            "trading.trade_review.summarize_buy_followup_outcomes",
            return_value=buy_raw,
        ), mock.patch(
            "trading.trade_review.summarize_sell_followup_outcomes",
            side_effect=RuntimeError("sell broken"),
        ), mock.patch(
            "trading.trade_review.summarize_deferred_sell_outcomes",
            return_value=defer_raw,
        ), mock.patch(
            "trading.trade_review.review_trades",
            return_value=_Empty(),
        ):
            snap = loader.load_trade_review(days=7)

        self.assertEqual(snap["buy"]["records"][0]["name"], "한싹")
        self.assertIsNone(snap["buy"]["records"][0]["chase_pct"])
        self.assertIsNone(snap["buy"]["avg_chase_pct"])
        self.assertEqual(snap["deferred"]["records"][0]["name"], "삼성전자")
        self.assertEqual(snap["sell"]["records"], [])
        self.assertIn("trade_review:sell:RuntimeError", snap.get("data_warning") or "")
        blob = JSONResponse(snap).body
        self.assertNotIn(b"NaN", blob)
        self.assertIn("삼성전자".encode("utf-8"), blob)


if __name__ == "__main__":
    unittest.main()
