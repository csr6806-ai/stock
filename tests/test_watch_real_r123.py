"""watch real R1 sync · R2 pulse · R3 logs.  python -m unittest tests.test_watch_real_r123"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading.external_account import Holding
from trading.external_watch_state import diff_risk_alerts, format_pulse, upsert_from_analysis
from trading.position_action import FULL_STOP, ActionRules, PositionAction


class SyncDiffTest(unittest.TestCase):
    def test_diff_new_del_qty(self) -> None:
        from kis.kis_external_sync import diff_holdings

        json_rows = [Holding("005930", "삼성전자", 10, 70000), Holding("000660", "하이닉스", 5, 100000)]
        live = [Holding("005930", "삼성전자", 8, 70000), Holding("035420", "NAVER", 2, 200000)]
        diffs = {d.code: d for d in diff_holdings(json_rows, live)}
        self.assertEqual(diffs["000660"].kind, "del")
        self.assertEqual(diffs["035420"].kind, "new")
        self.assertEqual(diffs["005930"].kind, "qty")

    def test_reject_non_hantu(self) -> None:
        from kis.kis_external_sync import assert_sync_account
        from kis.kis_session import KisSessionError

        with self.assertRaises(KisSessionError):
            assert_sync_account("삼증")


class RiskPulseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "state.json"
        self._patch = mock.patch("trading.external_watch_state._FILE", self.path)
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def test_floor_breach_and_golden(self) -> None:
        from types import SimpleNamespace

        holding = SimpleNamespace(code="005930", name="삼성전자")
        pos = SimpleNamespace(holding=holding, return_pct=-5.0, price=70000)
        guide = SimpleNamespace(final_floor_price=68000, rebound_target_price=72000)
        row = SimpleNamespace(
            position=pos,
            action=PositionAction("hold", "보유 관망", "x"),
            weight_pct=10.0,
            total_score=60,
            missed_guide=guide,
        )
        analysis = SimpleNamespace(portfolio=SimpleNamespace(account="한투"), rows=[row])
        upsert_from_analysis(analysis)

        live = SimpleNamespace(
            ok=True,
            holding=holding,
            return_pct=-9.0,
            price=67000,
        )
        rules = ActionRules(hard_stop_pct=-8.0, missed_stop_pct=-15.0, take_profit_pct=20.0)
        alerts = diff_risk_alerts(
            "한투",
            positions=[live],
            weight_fn=lambda p: 10.0,
            action_by_code={"005930": PositionAction(FULL_STOP, "전량 손절", "y")},
            rules=rules,
        )
        text = format_pulse("한투", alerts)
        self.assertIn("방어선", text)
        self.assertIn("골든타임", text)
        self.assertIn("액션악화", text)


class ReviewLogTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.snap = root / "external_snapshots.jsonl"
        self.adv = root / "external_advisor.jsonl"
        self._p1 = mock.patch("trading.external_review_log._SNAPSHOTS", self.snap)
        self._p2 = mock.patch("trading.external_review_log._ADVISOR", self.adv)
        self._p1.start()
        self._p2.start()

    def tearDown(self) -> None:
        self._p1.stop()
        self._p2.stop()
        self._tmp.cleanup()

    def test_snapshot_and_advisor_jsonl(self) -> None:
        from types import SimpleNamespace

        from trading.external_review_log import log_advisor_result, log_external_snapshot
        from trading.portfolio_advisor import AdvisorResult

        holding = SimpleNamespace(code="005930", name="삼성전자", qty=10, avg_price=70000.0)
        p = SimpleNamespace(holding=holding, price=71000, return_pct=1.4)
        pf = SimpleNamespace(account="한투", evaluated=[p], weight_pct=lambda _p: 12.5)
        with mock.patch(
            "trading.external_review_log.get_watch_real_log",
            return_value={"intraday_jsonl": True, "advisor_jsonl": True},
        ):
            log_external_snapshot(pf)
            log_advisor_result("한투", "anal", AdvisorResult(bullets=["조언1"], model="x"))
        snap_line = json.loads(self.snap.read_text(encoding="utf-8").strip())
        self.assertEqual(snap_line["code"], "005930")
        adv_line = json.loads(self.adv.read_text(encoding="utf-8").strip())
        self.assertEqual(adv_line["bullets"], ["조언1"])


if __name__ == "__main__":
    unittest.main()
