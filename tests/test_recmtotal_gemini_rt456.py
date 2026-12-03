"""recmtotal Gemini RT4 timing · RT5 book · RT6 plan RR.  python -m unittest tests.test_recmtotal_gemini_rt456"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.recm_total import TotalResult
from trading.recm_total_gemini import apply_book_conflict, apply_entry_timing, apply_plan_rr


def _item(code: str, name: str, total: int, *, gap: float = 2.0, rr: float = 2.0, low_reward: bool = False, sector: str = "반도체"):
    br = SimpleNamespace(supply_100=60, chart_100=50, aux_100=55, guard_applied=False, total=total)
    sec = SimpleNamespace(name=sector, code="X")
    fit = SimpleNamespace(sector=sec, kind="mega")
    plan = {"entry": 10000, "stop": 9500, "target": 11000, "rr": rr, "low_reward": low_reward, "stop_pct": -5, "target_pct": 10}
    metrics = {"gap_ma20": gap}
    ch = SimpleNamespace(
        code=code, name=name, raw_total=50, sector_fit=fit, market_panic=False, plan=plan, metrics=metrics, plan_adjust=0
    )
    return SimpleNamespace(
        chart=ch,
        sd=SimpleNamespace(total=60),
        total=total,
        news_pts=0,
        score_breakdown=lambda **_k: br,
    )


class EntryTimingTest(unittest.TestCase):
    def test_wait_notes(self) -> None:
        result = TotalResult("0", "cond", 2, "pullback", {})
        result.ranked = [_item("A", "가", 70, gap=12.0), _item("B", "나", 65, gap=1.0)]
        rows = [
            {"code": "A", "action": "WAIT", "rationale": "이격 과열"},
            {"code": "B", "action": "OK", "rationale": "적정"},
        ]
        with (
            mock.patch(
                "utils.settings.get_recmtotal_settings",
                return_value={"entry_timing": "advisory", "timing_top_n": 5, "cio_top_n": 5},
            ),
            mock.patch("trading.recm_total_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.recm_total_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            apply_entry_timing(result)
        self.assertIn("WAIT", result.timing_notes["A"])
        self.assertIn("OK", result.timing_notes["B"])


class BookConflictTest(unittest.TestCase):
    def test_skip_advice(self) -> None:
        result = TotalResult("0", "cond", 2, "pullback", {})
        result.ranked = [_item("A", "가", 70), _item("B", "나", 65, sector="바이오")]
        held = SimpleNamespace(
            positions={
                "H": SimpleNamespace(name="보유반도체", evaluation=1_000_000),
            }
        )
        rows = [
            {"code": "A", "action": "skip", "rationale": "반도체 편중"},
            {"code": "B", "action": "keep", "rationale": "분산"},
        ]
        with (
            mock.patch(
                "utils.settings.get_recmtotal_settings",
                return_value={"book_conflict": "advisory", "cio_top_n": 5},
            ),
            mock.patch("trading.portfolio_manager.get_portfolio", return_value=held),
            mock.patch("trading.portfolio_manager.stock_sector", return_value="반도체"),
            mock.patch("trading.recm_total_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.recm_total_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
            mock.patch("trading.recm_total_gemini.last_model_used", return_value="m"),
        ):
            lines = apply_book_conflict(result, host="http://x")
        self.assertIn("skip", result.book_notes["A"])
        self.assertTrue(any("skip" in ln for ln in lines))


class PlanRrTest(unittest.TestCase):
    def test_weak_rr(self) -> None:
        result = TotalResult("0", "cond", 1, "pullback", {})
        result.ranked = [_item("A", "가", 72, rr=0.8, low_reward=True)]
        rows = [{"code": "A", "verdict": "WEAK_RR", "rationale": "목표 여력 부족", "suggest": "손절 재설정"}]
        with (
            mock.patch(
                "utils.settings.get_recmtotal_settings",
                return_value={"plan_rr": "advisory", "plan_top_n": 3},
            ),
            mock.patch("trading.recm_total_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.recm_total_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            apply_plan_rr(result)
        self.assertIn("WEAK_RR", result.plan_notes["A"])
        self.assertIn("WEAK", result.plan_summary)


class SettingsRt456Test(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_recmtotal_settings

        cfg = get_recmtotal_settings()
        self.assertEqual(cfg["entry_timing"], "advisory")
        self.assertEqual(cfg["book_conflict"], "advisory")
        self.assertEqual(cfg["plan_rr"], "advisory")


if __name__ == "__main__":
    unittest.main()
