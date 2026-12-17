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
            }
        ]

        with mock.patch(
            "trading.buy_followup.load_buy_followup_outcomes",
            return_value=buy_rows,
        ), mock.patch(
            "trading.sell_followup.load_sell_followup_outcomes",
            return_value=sell_rows,
        ), mock.patch(
            "trading.deferred_sell.load_defer_outcomes",
            return_value=defer_rows,
        ):
            snap = loader.load_trade_review(days=7)

        self.assertEqual(snap["buy"]["total"], 2)
        self.assertEqual(snap["buy"]["cancelled"], 1)
        self.assertEqual(snap["buy"]["amended"], 1)
        self.assertEqual(snap["sell"]["reordered"], 1)
        self.assertEqual(snap["deferred"]["invalidated_rebound"], 1)
        blob = json.dumps(snap, ensure_ascii=False)
        self.assertNotIn("005930", blob)
        self.assertNotIn("000660", blob)
        self.assertNotIn("035720", blob)
        self.assertIn("삼성전자", blob)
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


if __name__ == "__main__":
    unittest.main()
