"""watch real Gemini WR1 rank · WR2 tension · WR3 ladder.  python -m unittest tests.test_watch_real_gemini_wr123"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.external_exit_pending import SoftExitItem
from trading.position_action import (
    FULL_STOP,
    HOLD,
    PositionAction,
    STRONG_HOLD,
    ActionRules,
)
from trading.watch_real_gemini import (
    apply_action_tension,
    apply_winner_ladder,
    rank_soft_exits,
)


def _row(code: str, name: str, ret: float, weight: float, kind: str, score: int | None):
    holding = SimpleNamespace(code=code, name=name, qty=10, avg_price=10000)
    pos = SimpleNamespace(holding=holding, return_pct=ret, price=11000, pnl=ret * 100)
    item = SimpleNamespace(total=score) if score is not None else None
    action = PositionAction(kind, kind, "reason")
    return SimpleNamespace(position=pos, weight_pct=weight, action=action, item=item, missed_guide=None)


class SoftExitRankTest(unittest.TestCase):
    def test_reorders_by_priority(self) -> None:
        items = [
            SoftExitItem("A", "가", "[매도]", "a", -5),
            SoftExitItem("B", "나", "[비중축소]", "b", -3),
        ]
        analysis = SimpleNamespace(
            rows=[
                _row("A", "가", -5, 10, FULL_STOP, 40),
                _row("B", "나", -3, 20, HOLD, 55),
            ]
        )
        rows = [
            {"code": "B", "priority": 1, "rationale": "비중 큼"},
            {"code": "A", "priority": 2, "rationale": "다음"},
        ]
        with (
            mock.patch(
                "utils.settings.get_portfolio_advisor",
                return_value={"soft_exit_rank": "advisory"},
            ),
            mock.patch("trading.watch_real_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.watch_real_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            out = rank_soft_exits(items, analysis)
        self.assertEqual([i.code for i in out], ["B", "A"])
        self.assertIn("비중", out[0].rank_note)


class ActionTensionTest(unittest.TestCase):
    def test_sell_vs_strong_score(self) -> None:
        analysis = SimpleNamespace(
            rules=ActionRules(hold_score=70, exit_score=60),
            rows=[_row("A", "가", -4.0, 15, FULL_STOP, 75)],
            tension_notes={},
            tension_summary="",
        )
        data = [{"code": "A", "stance": "favor_score", "rationale": "모멘텀 유지"}]
        with (
            mock.patch(
                "utils.settings.get_portfolio_advisor",
                return_value={"action_tension": "advisory"},
            ),
            mock.patch("trading.watch_real_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.watch_real_gemini.extract_text",
                return_value=(json.dumps(data, ensure_ascii=False), None),
            ),
            mock.patch("trading.watch_real_gemini.last_model_used", return_value="m"),
        ):
            apply_action_tension(analysis)
        self.assertIn("favor_score", analysis.tension_notes["A"])
        self.assertIn("긴장", analysis.tension_summary)


class WinnerLadderTest(unittest.TestCase):
    def test_ladder_lines(self) -> None:
        analysis = SimpleNamespace(
            rules=ActionRules(),
            rows=[_row("A", "가", 12.0, 18, STRONG_HOLD, 72)],
            winner_ladder_lines=[],
        )
        data = [{"code": "A", "ladder": "+15% 1/3 · +20% 1/3", "rationale": "분할"}]
        with (
            mock.patch(
                "utils.settings.get_portfolio_advisor",
                return_value={"winner_ladder": "advisory", "winner_ladder_min_pct": 8},
            ),
            mock.patch("trading.watch_real_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.watch_real_gemini.extract_text",
                return_value=(json.dumps(data, ensure_ascii=False), None),
            ),
            mock.patch("trading.watch_real_gemini.last_model_used", return_value="m"),
        ):
            apply_winner_ladder(analysis)
        self.assertTrue(any("1/3" in ln for ln in analysis.winner_ladder_lines))


class SettingsWrTest(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_portfolio_advisor

        cfg = get_portfolio_advisor()
        self.assertEqual(cfg["soft_exit_rank"], "advisory")
        self.assertEqual(cfg["action_tension"], "advisory")
        self.assertEqual(cfg["winner_ladder"], "advisory")


if __name__ == "__main__":
    unittest.main()
