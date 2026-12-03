"""recmtotal Gemini RT1 CIO · RT2 basket · RT3 critique.  python -m unittest tests.test_recmtotal_gemini_rt123"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.expert_review import ExpertVerdict, ReviewResult
from trading.recm_total import TotalResult
from trading.recm_total_gemini import apply_recm_basket, apply_recm_cio, apply_recm_critique


def _item(code: str, name: str, total: int, supply: int = 60, chart: int = 50, sector: str = "반도체") -> SimpleNamespace:
    br = SimpleNamespace(
        supply_100=supply,
        chart_100=chart,
        aux_100=55,
        guard_applied=False,
        total=total,
    )
    sec = SimpleNamespace(name=sector, code="X")
    fit = SimpleNamespace(sector=sec, kind="mega")
    ch = SimpleNamespace(code=code, name=name, raw_total=chart, sector_fit=fit, market_panic=False)
    sd = SimpleNamespace(total=supply)
    item = SimpleNamespace(
        chart=ch,
        sd=sd,
        total=total,
        news_pts=0,
        score_breakdown=lambda **_k: br,
    )
    # total is property-like — set as attribute already
    return item


class RecmCioTest(unittest.TestCase):
    def test_advisory_notes(self) -> None:
        items = [_item("A", "가", 70), _item("B", "나", 55)]
        result = TotalResult("0", "cond", 2, "pullback", {})
        result.ranked = items
        review = ReviewResult(
            verdicts={
                "A": ExpertVerdict("A", "APPROVE", 80, "ok"),
                "B": ExpertVerdict("B", "REJECT", 70, "no"),
            }
        )
        with (
            mock.patch(
                "utils.settings.get_recmtotal_settings",
                return_value={"gemini_cio": "advisory", "cio_top_n": 5},
            ),
            mock.patch("utils.settings.get_auto_buy_settings", return_value={"min_score": 50}),
            mock.patch("trading.recm_total_gemini.review_orders", return_value=review),
        ):
            apply_recm_cio(result)
        self.assertIn("APPROVE", result.cio_notes["A"])
        self.assertIn("advisory", result.cio_summary)


class RecmBasketTest(unittest.TestCase):
    def test_rule_concentration_and_gemini(self) -> None:
        items = [
            _item("A", "가", 70, sector="반도체"),
            _item("B", "나", 65, sector="반도체"),
            _item("C", "다", 60, sector="바이오"),
        ]
        result = TotalResult("0", "cond", 3, "pullback", {"10": SimpleNamespace(state="Bear", score=-5)})
        result.ranked = items
        fake = {
            "concentration": "반도체 편중",
            "weight_conflict": "Bear에 수급가중 과다",
            "suggest_setweight": "chart +5",
            "bullets": ["테마 분산 권고"],
        }
        fake_json = json.dumps(fake, ensure_ascii=False)
        with (
            mock.patch(
                "utils.settings.get_recmtotal_settings",
                return_value={"basket_advisory": True, "cio_top_n": 5, "concentration_warn_pct": 40},
            ),
            mock.patch(
                "trading.recm_total_gemini.post_gemini",
                return_value=({}, None),
            ),
            mock.patch("trading.recm_total_gemini.extract_text", return_value=(fake_json, None)),
            mock.patch("trading.recm_total_gemini.last_model_used", return_value="m"),
        ):
            lines = apply_recm_basket(result)
        self.assertTrue(any("반도체" in ln for ln in lines))
        self.assertTrue(any("집중" in ln or "편중" in ln for ln in lines))


class RecmCritiqueTest(unittest.TestCase):
    def test_promote_demote_notes(self) -> None:
        items = [
            _item("A", "가", 52),
            _item("B", "나", 48),
            _item("C", "다", 70),
        ]
        result = TotalResult("0", "cond", 3, "pullback", {})
        result.ranked = items
        rows = [
            {"code": "A", "action": "demote", "rationale": "수급만 높음", "missed_winner_risk": ""},
            {"code": "B", "action": "promote", "rationale": "차트 반등", "missed_winner_risk": "중간"},
        ]
        with (
            mock.patch(
                "utils.settings.get_recmtotal_settings",
                return_value={
                    "component_critique": "advisory",
                    "border_band": 5,
                    "critique_extra_n": 5,
                    "cio_top_n": 3,
                },
            ),
            mock.patch("utils.settings.get_auto_buy_settings", return_value={"min_score": 50}),
            mock.patch(
                "trading.recm_total_gemini.post_gemini",
                return_value=({}, None),
            ),
            mock.patch(
                "trading.recm_total_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            summary = apply_recm_critique(result)
        self.assertIn("promote", result.critique_notes["B"])
        self.assertIn("demote", result.critique_notes["A"])
        self.assertIn("advisory", summary)


class SettingsTest(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_recmtotal_settings

        cfg = get_recmtotal_settings()
        self.assertEqual(cfg["gemini_cio"], "advisory")
        self.assertTrue(cfg["basket_advisory"])
        self.assertEqual(cfg["component_critique"], "advisory")


if __name__ == "__main__":
    unittest.main()
