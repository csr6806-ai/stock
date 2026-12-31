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
        self.assertIn("hold_review", snap)
        self.assertEqual(snap["closed_trades"][0].get("hold_verdict"), "unknown")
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

    def test_hold_period_sell_check_by_strategy(self) -> None:
        from datetime import datetime

        from dashboard import data_loader as loader

        class _Trip:
            def __init__(self, **kwargs):
                self.name = kwargs.get("name", "점검종목")
                self.code = kwargs.get("code", "")
                self.entry_time = kwargs["entry_time"]
                self.exit_time = kwargs["exit_time"]
                self.exit_category = kwargs.get("exit_category", "자동 청산")
                self.exit_reason = kwargs.get("exit_reason", "손절")
                self.entry_reason = kwargs.get("entry_reason", "")
                self.entry_strategy = kwargs.get("entry_strategy", "auto_buy")
                self.exit_strategy = kwargs.get("exit_strategy", "auto_stop")
                self.pnl_pct = 1.0
                self.pnl = 1000
                self.hold_days = 1.0
                self.qty = kwargs.get("qty", 0)

        trips = [
            _Trip(
                name="단타종목",
                code="111111",
                entry_time=datetime(2026, 12, 18, 10, 0),
                exit_time=datetime(2026, 12, 18, 14, 30),
                entry_reason="단타 조건 편입",
                qty=3,
            ),
            _Trip(
                name="스윙종목",
                code="222222",
                entry_time=datetime(2026, 12, 14, 10, 0),
                exit_time=datetime(2026, 12, 29, 11, 0),
                entry_reason="스윙 조건 편입",
            ),
            _Trip(
                name="역매종목",
                code="333333",
                entry_time=datetime(2026, 12, 14, 10, 0),
                exit_time=datetime(2026, 12, 21, 15, 20),
                exit_reason="전략 보유 기한 만기 청산",
                entry_reason="역매공파 조건 편입",
            ),
            _Trip(
                name="늦은단타",
                code="444444",
                entry_time=datetime(2026, 12, 18, 10, 0),
                exit_time=datetime(2026, 12, 22, 10, 0),
                entry_reason="단기 매수",
            ),
        ]

        class _Review:
            pass

        _Review.trips = trips

        meta = {
            "555555": {
                "strategy_key": "스윙",
                "bought_date": "2026-12-14",
                "primary_cond_name": "스윙",
            }
        }
        auto = {
            "items": [
                {"stk_cd": "555555", "stk_nm": "남은스윙", "qty": 2, "status": "held"},
            ]
        }

        with mock.patch(
            "trading.buy_followup.load_buy_followup_outcomes", return_value=[]
        ), mock.patch(
            "trading.sell_followup.load_sell_followup_outcomes", return_value=[]
        ), mock.patch(
            "trading.deferred_sell.load_defer_outcomes", return_value=[]
        ), mock.patch(
            "trading.trade_review.review_trades", return_value=_Review()
        ), mock.patch(
            "trading.condition_strategy.load_position_strategy_meta", return_value=meta
        ), mock.patch(
            "trading.trade_journal.load_journal", return_value=[]
        ), mock.patch.object(
            loader, "_safe_json", side_effect=lambda path, default: (
                (auto, None) if str(path).endswith("auto_stops.json") else (default, None)
            )
        ), mock.patch.object(
            loader,
            "_dashboard_now",
            return_value=datetime(2026, 12, 29, 16, 0, tzinfo=__import__("datetime").timezone.utc),
        ):
            snap = loader.load_trade_review(days=30)

        by_name = {row["name"]: row for row in snap["closed_trades"]}
        self.assertEqual(by_name["단타종목"]["hold_strategy"], "단타(단기)")
        self.assertEqual(by_name["단타종목"]["hold_verdict"], "within")
        self.assertEqual(by_name["단타종목"]["hold_bdays"], 0)
        hold_qty = next(row for row in snap["hold_review"]["rows"] if row.get("name") == "단타종목")
        self.assertEqual(hold_qty.get("qty"), 3)
        self.assertEqual(by_name["스윙종목"]["hold_verdict"], "overdue")
        self.assertEqual(by_name["역매종목"]["hold_verdict"], "expiry")
        self.assertEqual(by_name["늦은단타"]["hold_strategy"], "단타(단기)")
        self.assertEqual(by_name["늦은단타"]["hold_verdict"], "overdue")
        hold = snap["hold_review"]
        self.assertGreaterEqual(hold["within"], 1)
        self.assertGreaterEqual(hold["overdue"], 2)
        self.assertGreaterEqual(hold["expiry"], 1)
        self.assertEqual(hold["open_overdue"], 1)
        open_row = next(row for row in hold["rows"] if row.get("kind") == "open_hold")
        self.assertEqual(open_row["name"], "남은스윙")
        self.assertEqual(open_row["hold_verdict"], "open_overdue")
        self.assertEqual(open_row.get("qty"), 2)
        blob = json.dumps(snap, ensure_ascii=False)
        for code in ("111111", "222222", "333333", "444444", "555555"):
            self.assertNotIn(code, blob)
        self.assertTrue(any("보유 기한" in line for line in snap.get("lessons") or []))

    def test_older_strategy_meta_still_labels_hold(self) -> None:
        from datetime import date, datetime, timezone

        from dashboard import data_loader as loader

        class _Trip:
            name = "삼천당점검"
            code = "000250"
            entry_time = datetime(2026, 12, 28, 10, 37)
            exit_time = datetime(2026, 12, 28, 10, 38)
            exit_category = "자동 청산"
            exit_reason = "전략 보유 기한 만기 청산"
            entry_reason = "종합 65점 · 신규 진입"
            entry_strategy = "auto_buy"
            exit_strategy = "auto_stop"
            pnl_pct = 0.0
            pnl = 0
            hold_days = 0.0
            qty = 1

        class _Review:
            trips = [_Trip()]

        meta = {
            "000250": {
                "strategy_key": "단타",
                "bought_date": "2026-12-21",
                "primary_cond_name": "오전장 단타",
            }
        }
        with mock.patch(
            "trading.buy_followup.load_buy_followup_outcomes", return_value=[]
        ), mock.patch(
            "trading.sell_followup.load_sell_followup_outcomes", return_value=[]
        ), mock.patch(
            "trading.deferred_sell.load_defer_outcomes", return_value=[]
        ), mock.patch(
            "trading.trade_review.review_trades", return_value=_Review()
        ), mock.patch(
            "trading.condition_strategy.load_position_strategy_meta", return_value=meta
        ), mock.patch(
            "trading.trade_journal.load_journal", return_value=[]
        ), mock.patch.object(
            loader, "_safe_json", side_effect=lambda path, default: (default, None)
        ), mock.patch.object(
            loader,
            "_dashboard_now",
            return_value=datetime(2026, 12, 29, 16, 0, tzinfo=timezone.utc),
        ):
            snap = loader.load_trade_review(days=30)

        row = snap["closed_trades"][0]
        self.assertEqual(row["hold_strategy"], "단타(단기)")
        self.assertNotEqual(row["hold_verdict"], "unknown")
        hold_row = next(item for item in snap["hold_review"]["rows"] if item.get("name") == "삼천당점검")
        self.assertEqual(hold_row["hold_strategy"], "단타(단기)")
        from dashboard.data_loader import _meta_bought_matches_entry

        self.assertTrue(_meta_bought_matches_entry("2026-12-21", date(2026, 12, 28)))
        self.assertFalse(_meta_bought_matches_entry("2026-12-29", date(2026, 12, 28)))
        self.assertFalse(_meta_bought_matches_entry("2026-12-01", date(2026, 12, 28)))

    def test_hold_sell_failure_detail_hides_code(self) -> None:
        from datetime import datetime, timezone

        from dashboard import data_loader as loader

        class _Review:
            trips = []

        failure = {
            "at": "2026-12-30T15:15:04+09:00",
            "phase": "close",
            "code": "028300",
            "name": "HLB제약",
            "qty": 3,
            "hold_reason": "단타 당일 청산(15:15 도달)",
            "ok": False,
            "fail_message": "[2000](800033:모의투자 매도가능수량이 부족합니다.)",
        }
        later_fill = {
            "time": datetime(2026, 12, 30, 15, 17, 11),
            "name": "HLB제약",
            "code": "028300",
            "side": "매도",
            "qty": 3,
            "price": 41000,
            "strategy": "auto_stop",
            "strategy_label": "자동손절",
        }
        real_json = loader._safe_json

        def _json_without_holdings(path, default):
            if str(path).endswith("auto_stops.json"):
                return {"items": []}, None
            return real_json(path, default)

        with mock.patch(
            "trading.buy_followup.load_buy_followup_outcomes", return_value=[]
        ), mock.patch(
            "trading.sell_followup.load_sell_followup_outcomes", return_value=[]
        ), mock.patch(
            "trading.deferred_sell.load_defer_outcomes", return_value=[]
        ), mock.patch(
            "trading.trade_review.review_trades", return_value=_Review()
        ), mock.patch(
            "trading.condition_strategy.load_position_strategy_meta", return_value={}
        ), mock.patch(
            "trading.trade_journal.load_journal", return_value=[]
        ), mock.patch(
            "trading.hold_expiry_log.load_hold_sells", return_value=[failure]
        ), mock.patch.object(
            loader,
            "load_recent_trade_fills",
            return_value=[later_fill],
        ), mock.patch.object(
            loader,
            "_safe_json",
            side_effect=_json_without_holdings,
        ), mock.patch.object(
            loader,
            "_dashboard_now",
            return_value=datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc),
        ), mock.patch.object(
            loader, "_open_hold_checks", return_value=[]
        ):
            snap = loader.load_trade_review(days=7)
            enriched = loader._hold_schedule_error(
                "hold_close",
                "2026-12-30T15:15:09+09:00",
                "보유기간 매도 실패 6건",
            )
            missing = loader._hold_schedule_error(
                "hold_catchup",
                "2026-12-30T10:00:08+09:00",
                "보유기간 매도 실패 1건",
            )

        hold = snap["hold_review"]
        self.assertEqual(hold["sell_failed"], 1)
        row = hold["failures"][0]
        self.assertEqual(row["name"], "HLB제약")
        self.assertEqual(row["qty"], 3)
        self.assertIn("15:15", row["phase_label"])
        self.assertIn("단타 당일 청산", row["hold_reason"])
        self.assertIn("800033", row["fail_message"])
        self.assertIn("팔 수 있는 수량", row["fail_explain"])
        self.assertEqual(row["follow_status"], "cleared")
        self.assertEqual(row["follow_label"], "이후 전량 매도")
        self.assertIn("잔량이 없습니다", row["follow_summary"])
        self.assertEqual(row["follow_events"][0]["qty"], 3)
        self.assertIn("추가 매도는 필요 없습니다", row["next_action"])
        self.assertEqual(hold["follow_cleared"], 1)
        self.assertNotIn("_code", row)
        blob = json.dumps(snap, ensure_ascii=False)
        self.assertNotIn("028300", blob)
        self.assertTrue(any("매도 실패" in line for line in snap.get("lessons") or []))
        self.assertIn("HLB제약", enriched)
        self.assertIn("800033", enriched)
        self.assertIn("매매복기", missing)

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

        def fake_upsert(key, payload, data_warning="", client=None, force=False):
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


class AnalyticsChangelogGuardTest(unittest.TestCase):
    def test_changelog_notice_is_not_a_guard(self) -> None:
        from dashboard import data_loader as loader

        events = [
            {
                "ts": "2026-12-31T18:02:23",
                "category": "SELL",
                "title": "[변경이력] 배포·재기동 후 적용된 변경",
                "body": "매도 차단 문제를 고쳤습니다",
            }
        ]
        with mock.patch(
            "trading.trade_review.review_trades", return_value=type("R", (), {"trips": []})()
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events", return_value=events
        ), mock.patch.object(loader, "_load_hold_sources", return_value=({}, [])):
            snap = loader.load_analytics(days=7)
        reasons = [row.get("reason") for row in snap.get("guard_skips") or []]
        self.assertFalse(any("변경이력" in str(reason) for reason in reasons))


class AnalyticsReasonKoreanTest(unittest.TestCase):
    def test_liquidation_reasons_are_korean(self) -> None:
        from datetime import datetime

        from dashboard import data_loader as loader

        class _Trip:
            exit_time = datetime(2026, 12, 30, 15, 10)
            entry_time = exit_time
            exit_category = "auto_sell_followup"
            exit_reason = "auto_sell_followup"
            pnl = -100
            qty = 1
            entry_price = 1000
            exit_price = 900
            name = "점검"
            code = ""
            entry_reason = ""
            entry_strategy = "auto_buy"
            exit_strategy = "auto_sell_followup"
            pnl_pct = -1
            hold_days = 0
            sector_name = ""
            mfe_pct = None
            mae_pct = None

        class _Unknown(_Trip):
            exit_category = "미상"
            exit_reason = "미상"
            exit_strategy = "미상"
            qty = 2
            name = "미상기록"

        class _Review:
            trips = [_Trip(), _Unknown()]

        with mock.patch(
            "trading.trade_review.review_trades", return_value=_Review()
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events", return_value=[]
        ), mock.patch.object(loader, "_load_hold_sources", return_value=({}, [])):
            snap = loader.load_analytics(days=7)
        reasons = [row["reason"] for row in snap.get("liquidation_reasons") or []]
        self.assertIn("매도 진단 후속", reasons)
        self.assertIn("전략 기록 없음", reasons)
        self.assertNotIn("auto_sell_followup", reasons)
        self.assertNotIn("미상", reasons)


class OverviewStrategyKoreanTest(unittest.TestCase):
    def test_overview_fill_labels_are_korean(self) -> None:
        from dashboard import data_loader as loader

        self.assertEqual(loader._strategy_label("auto_buy"), "자동 매수")
        self.assertEqual(loader._strategy_label("auto_sell_followup"), "매도 진단 후속")
        self.assertEqual(loader._strategy_label("미상"), "전략 기록 없음")
        self.assertEqual(loader._fill_strategy_line("자동 매수"), "전략 자동 매수")
        self.assertEqual(loader._fill_strategy_line("전략 기록 없음"), "전략 기록 없음")
        self.assertNotIn("전략 전략", loader._fill_strategy_line("전략 기록 없음"))


class ReviewStrategyKoreanTest(unittest.TestCase):
    def test_exit_card_strategies_are_korean(self) -> None:
        from datetime import datetime

        from dashboard import data_loader as loader

        class _Trip:
            name = "삼성카드"
            code = "029780"
            entry_time = datetime(2026, 12, 29, 10, 0)
            exit_time = datetime(2026, 12, 29, 14, 0)
            exit_category = "자동 청산"
            exit_reason = "매도"
            entry_reason = ""
            entry_strategy = "auto buy"
            exit_strategy = "auto_sell_followup"
            pnl_pct = -1.0
            pnl = -100
            hold_days = 0.0
            qty = 13
            entry_price = 1000
            exit_price = 990
            sector_name = ""
            mfe_pct = None
            mae_pct = None

        row = loader._trip_exit_detail(_Trip())
        blob = f"{row['entry_strategy']} {row['exit_strategy']}"
        self.assertEqual(row["entry_strategy"], "자동 매수")
        self.assertEqual(row["exit_strategy"], "매도 진단 후속")
        self.assertNotIn("auto buy", blob)
        self.assertNotIn("auto_sell_followup", blob)
        self.assertEqual(loader.review_strategy_label("미상"), "전략 기록 없음")
        self.assertEqual(loader.review_strategy_label("telegram_followup"), "수동 주문 후속")


class AnalyticsHolidayPnlTest(unittest.TestCase):
    def test_daily_pnl_skips_christmas_exit(self) -> None:
        from datetime import datetime

        from dashboard import data_loader as loader

        class _Trip:
            def __init__(self, exit_time, pnl):
                self.exit_time = exit_time
                self.pnl = pnl
                self.exit_category = "자동 청산"
                self.exit_reason = "청산"
                self.qty = 1
                self.entry_price = 1000
                self.exit_price = 1000
                self.name = "점검"
                self.code = ""
                self.entry_time = exit_time
                self.entry_reason = ""
                self.entry_strategy = ""
                self.exit_strategy = ""
                self.pnl_pct = 0
                self.hold_days = 0
                self.sector_name = ""
                self.mfe_pct = None
                self.mae_pct = None

        class _Review:
            trips = [
                _Trip(datetime(2026, 12, 25, 15, 10), -89821),
                _Trip(datetime(2026, 12, 24, 15, 10), -1000),
            ]

        with mock.patch(
            "trading.trade_review.review_trades", return_value=_Review()
        ), mock.patch(
            "utils.dashboard_events.load_dashboard_events", return_value=[]
        ), mock.patch.object(loader, "_load_hold_sources", return_value=({}, [])):
            snap = loader.load_analytics(days=14)
        dates = [row["date"] for row in snap.get("daily_pnl") or []]
        self.assertIn("2026-12-24", dates)
        self.assertNotIn("2026-12-25", dates)


class OverviewHolidayFillTest(unittest.TestCase):
    def test_overview_fills_skip_christmas_file(self) -> None:
        import csv
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from dashboard import data_loader as loader
        from utils import trade_log_paths

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            trade_log_paths, "_LOG_DIR", Path(tmp)
        ), mock.patch.object(
            loader,
            "_dashboard_now",
            return_value=datetime(2026, 12, 31, 18, 0, tzinfo=ZoneInfo("Asia/Seoul")),
        ), mock.patch.object(loader, "_load_sell_journal", return_value=[]):
            path = Path(tmp) / "20261225_paper.csv"
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["체결시간", "종목명", "매수매도", "가격", "수량", "전략", "남은주식수량", "종목코드"])
                writer.writerow(["2026-12-25 09:13:51", "한화오션", "매수", "53603", "61", "체결보정", "61", "042660"])
            fills = loader.load_recent_trade_fills(days=10)
        self.assertFalse(any(str(row.get("time") or "").startswith("2026-12-25") for row in fills))


if __name__ == "__main__":
    unittest.main()
