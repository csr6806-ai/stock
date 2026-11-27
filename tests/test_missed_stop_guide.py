"""손절 놓침(Missed Stop-Loss) 대응.  python -m unittest tests.test_missed_stop_guide"""

import re
import unittest

from trading import position_action as pa
from trading.report_format import format_external_analysis_report

RULES = pa.ActionRules()


class MissedStopMatrixTest(unittest.TestCase):
    def test_golden_full_stop(self) -> None:
        a = pa.determine_position_action(-9.0, 99, RULES)
        self.assertEqual(a.kind, pa.FULL_STOP)

    def test_golden_upper_bound(self) -> None:
        a = pa.determine_position_action(-14.9, 30, RULES)
        self.assertEqual(a.kind, pa.FULL_STOP)

    def test_missed_rebound_high_score(self) -> None:
        a = pa.determine_position_action(-18.0, 65, RULES)
        self.assertEqual(a.kind, pa.REBOUND_EXIT)

    def test_missed_collapse_low_score(self) -> None:
        a = pa.determine_position_action(-18.0, 35, RULES)
        self.assertEqual(a.kind, pa.MISSED_STOP_EXIT)

    def test_missed_none_score(self) -> None:
        a = pa.determine_position_action(-20.0, None, RULES)
        self.assertEqual(a.kind, pa.MISSED_STOP_EXIT)

    def test_deep_hold_high_score(self) -> None:
        a = pa.determine_position_action(-35.0, 70, RULES)
        self.assertEqual(a.kind, pa.DEEP_LOSS_HOLD)

    def test_deep_collapse(self) -> None:
        a = pa.determine_position_action(-35.0, 40, RULES)
        self.assertEqual(a.kind, pa.MISSED_STOP_EXIT)


class BuildGuideTest(unittest.TestCase):
    def test_rebound_prices(self) -> None:
        g = pa.build_missed_stop_guide(
            return_pct=-18.0,
            price=50_000,
            avg_price=62_000,
            weight_pct=20.0,
            total_score=65,
            rules=RULES,
            chart={"plan": {"target": 61_500}},
            action_kind=pa.REBOUND_EXIT,
        )
        self.assertEqual(g.stage, pa.STAGE_MISSED_STOP)
        self.assertGreater(g.rebound_target_price, 50_000)
        self.assertLess(g.final_floor_price, 50_000)
        self.assertLessEqual(g.rebound_target_price, 62_000)

    def test_mid_score_rebound_band(self) -> None:
        a = pa.determine_position_action(-18.0, 50, RULES)
        self.assertEqual(a.kind, pa.REBOUND_EXIT)


class ReportRenderTest(unittest.TestCase):
    def test_analysis_report_no_emoji_and_guide(self) -> None:
        from trading.external_account import ExternalPortfolio, Holding, PositionEval

        pf = ExternalPortfolio(
            "한투",
            "",
            [PositionEval(Holding("005930", "삼성", 10, 60_000), 50_000, -18.0)],
        )
        action = pa.determine_position_action(-18.0, 65, RULES)
        guide = pa.build_missed_stop_guide(
            return_pct=-18.0,
            price=50_000,
            avg_price=60_000,
            weight_pct=40.0,
            total_score=65,
            rules=RULES,
            action_kind=action.kind,
        )
        from types import SimpleNamespace

        br = SimpleNamespace(supply_100=68, chart_100=55, aux_100=62)
        item = SimpleNamespace(
            total=64,
            score_breakdown=lambda: br,
            chart=SimpleNamespace(plan={}, metrics={}),
            data=None,
        )
        row = pa.PositionAnalysis(pf.evaluated[0], 100.0, action, item, missed_guide=guide)
        analysis = pa.AccountAnalysis(pf, RULES, rows=[row])
        text = format_external_analysis_report(analysis)
        self.assertIn("반등 탈출가", text)
        self.assertIn("최종 방어선", text)
        self.assertIsNone(re.search(r"[\U0001F000-\U0001FAFF]", text))


if __name__ == "__main__":
    unittest.main()