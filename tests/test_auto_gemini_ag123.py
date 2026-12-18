"""auto Gemini AG1 panic soft · AG2 tranche · AG3 basket.  python -m unittest tests.test_auto_gemini_ag123"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from trading.auto_gemini import (
    apply_buy_basket_gate,
    apply_review_to_panic,
    apply_scale_in_gate,
    apply_tranche_gemini_gate,
)
from trading.expert_review import ExpertVerdict, ReviewResult
from trading.panic_review import PanicOrder


def _panic(code: str, pct: int = 30) -> PanicOrder:
    return PanicOrder(code, code, "0", pct, 9000, 8900, "low", False, 10000)


class PanicSoftApplyTest(unittest.TestCase):
    def test_soft_caution_and_reject(self) -> None:
        a, b, c = _panic("A", 40), _panic("B", 30), _panic("C", 30)
        review = ReviewResult(
            verdicts={
                "A": ExpertVerdict("A", "CAUTION", 70, "축소"),
                "B": ExpertVerdict("B", "REJECT", 80, "보류"),
                "C": ExpertVerdict("C", "APPROVE", 90, "실행"),
            }
        )
        kept, excluded = apply_review_to_panic([a, b, c], review, "soft")
        self.assertEqual({o.code for o in kept}, {"A", "C"})
        self.assertEqual(kept[0].budget_pct, 20)
        self.assertEqual([o.code for o in excluded], ["B"])

    def test_strict_y_excluded(self) -> None:
        b = _panic("B")
        review = ReviewResult(verdicts={"B": ExpertVerdict("B", "REJECT", 80, "보류")})
        kept, excluded = apply_review_to_panic([b], review, "strict")
        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0].y_excluded)
        self.assertEqual(excluded, [])

    def test_skip_fail_open(self) -> None:
        a = _panic("A", 40)
        kept, excluded = apply_review_to_panic([a], ReviewResult(skipped="quota"), "soft")
        self.assertEqual(kept[0].budget_pct, 40)
        self.assertEqual(excluded, [])


class TrancheGateTest(unittest.TestCase):
    def test_halt_softens_to_half_by_default(self) -> None:
        from trading.auto_buy import AutoBuyResult, BuyCandidate

        result = AutoBuyResult(1_000_000, "0", 50)
        a = BuyCandidate(1, "A", "가", 70, 60, 1000, 10000)
        a.step = 1
        b = BuyCandidate(2, "B", "나", 72, 60, 1000, 10000)
        b.step = 2
        c = BuyCandidate(3, "C", "다", 80, 60, 1000, 10000)  # step0 — not gated
        result.ranked = [a, b, c]
        rows = [
            {
                "code": "A",
                "action": "HALT",
                "rationale": "현재 3차 매수 단계 이후 추가 진입은 리스크 대비 기대 수익률이 낮음",
            },
            {"code": "B", "action": "HALF", "rationale": "축소"},
        ]
        with (
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.auto_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            apply_tranche_gemini_gate(
                result, {"tranche_gemini": "confirm", "tranche_halt_soften": True}
            )
        self.assertEqual(a.skip, "")
        self.assertEqual(a.gemini_scale, 0.5)
        self.assertIn("HALT→½", a.note)
        self.assertEqual(b.gemini_scale, 0.5)
        self.assertFalse(c.skip)
        self.assertIn("HALT→½", result.tranche_gate_summary)

    def test_halt_hard_skip_when_soften_off(self) -> None:
        from trading.auto_buy import AutoBuyResult, BuyCandidate

        result = AutoBuyResult(1_000_000, "0", 50)
        a = BuyCandidate(1, "A", "가", 70, 60, 1000, 10000)
        a.step = 1
        result.ranked = [a]
        rows = [{"code": "A", "action": "HALT", "rationale": "테시스 붕괴"}]
        with (
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.auto_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            apply_tranche_gemini_gate(
                result, {"tranche_gemini": "confirm", "tranche_halt_soften": False}
            )
        self.assertTrue(a.skip.startswith("AI 분할 HALT"))

    def test_extended_step_excluded_from_gate(self) -> None:
        """소액연장(step≥3)은 분할 게이트 대상 아님 — AI가 '3차 이후'로 HALT 못 함."""
        from trading.auto_buy import AutoBuyResult, BuyCandidate
        from trading.fractional_manager import MAX_STEP

        result = AutoBuyResult(1_000_000, "0", 50)
        ext = BuyCandidate(1, "E", "연장", 64, 60, 1000, 10000)
        ext.step = MAX_STEP
        ext.buy_step_cap = 7
        ext.holding_krw = 500_000
        result.ranked = [ext]
        with mock.patch("trading.auto_gemini.post_gemini") as post:
            apply_tranche_gemini_gate(result, {"tranche_gemini": "confirm"})
        post.assert_not_called()
        self.assertEqual(ext.skip, "")
        self.assertIn("소액연장", result.tranche_gate_summary)


class BasketGateTest(unittest.TestCase):
    def test_skip_on_concentration(self) -> None:
        from trading.auto_buy import AutoBuyResult, BuyCandidate

        result = AutoBuyResult(1_000_000, "0", 50)
        sec = SimpleNamespace(name="반도체", code="X")
        fit = SimpleNamespace(sector=sec, kind="mega")
        a = BuyCandidate(1, "A", "가", 70, 60, 1000, 10000, sector=fit)
        b = BuyCandidate(2, "B", "나", 68, 60, 1000, 10000, sector=fit)
        result.ranked = [a, b]
        portfolio = SimpleNamespace(
            positions={
                "H": SimpleNamespace(name="보유", evaluation=1_000_000),
            }
        )
        rows = [
            {"code": "A", "action": "skip", "rationale": "반도체 편중"},
            {"code": "B", "action": "scale_half", "rationale": "축소"},
        ]
        with (
            mock.patch("trading.portfolio_manager.stock_sector", return_value="반도체"),
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.auto_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
            mock.patch("trading.auto_gemini.last_model_used", return_value="m"),
        ):
            apply_buy_basket_gate(
                result,
                portfolio,
                {
                    "basket_gate": "confirm",
                    "buy_concentration_warn_pct": 40,
                    "basket_skip_to_half": True,
                    "auto_place_above": 65,
                },
            )
        self.assertEqual(a.skip, "")
        self.assertAlmostEqual(a.gemini_scale, 0.5)
        self.assertIn("skip→½", a.note)
        self.assertEqual(b.gemini_scale, 0.5)
        self.assertIn("바스켓게이트", result.basket_gate_summary)


class ScaleInGateTest(unittest.TestCase):
    def test_halt_softens_to_half_by_default(self) -> None:
        from trading.auto_buy import AutoBuyResult, BuyCandidate
        from trading.recm_scoring import ScaleIn

        result = AutoBuyResult(1_000_000, "0", 50)
        a = BuyCandidate(1, "010140", "삼성중공업", 58, 65, 1000, 10000)
        a.scale_in = ScaleIn("add", qty=7, avg_price=15970, return_bp=-13)
        a.held_qty = 7
        a.held_avg = 15970
        result.ranked = [a]
        rows = [
            {
                "code": "010140",
                "action": "HALT",
                "rationale": "기술적 반등 구간이나 하락 추세 지속 중으로 관망",
            }
        ]
        with (
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.auto_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            apply_scale_in_gate(
                result, {"scale_in_gemini": "confirm", "scale_in_halt_soften": True}
            )
        self.assertEqual(a.skip, "")
        self.assertEqual(a.gemini_scale, 0.5)
        self.assertIn("HALT→½", a.note)
        self.assertEqual(a.scale_in_action, "HALT→HALF")
        self.assertIn("HALT→½", result.scale_in_gate_summary)

    def test_halt_hard_skip_when_soften_off(self) -> None:
        from trading.auto_buy import AutoBuyResult, BuyCandidate
        from trading.recm_scoring import ScaleIn

        result = AutoBuyResult(1_000_000, "0", 50)
        a = BuyCandidate(1, "010140", "삼성중공업", 58, 65, 1000, 10000)
        a.scale_in = ScaleIn("add", qty=7, avg_price=15970)
        result.ranked = [a]
        rows = [{"code": "010140", "action": "HALT", "rationale": "물타기"}]
        with (
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch(
                "trading.auto_gemini.extract_text",
                return_value=(json.dumps(rows, ensure_ascii=False), None),
            ),
        ):
            apply_scale_in_gate(
                result, {"scale_in_gemini": "confirm", "scale_in_halt_soften": False}
            )
        self.assertTrue(a.skip.startswith("AI 추매 HALT"))
        self.assertEqual(a.qty, 0)


class SettingsAgTest(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_auto_buy_settings

        cfg = get_auto_buy_settings()
        self.assertEqual(cfg["panic_gemini_action"], "soft")
        self.assertEqual(cfg["tranche_gemini"], "confirm")
        self.assertTrue(cfg["tranche_halt_soften"])
        self.assertTrue(cfg["scale_in_halt_soften"])
        self.assertEqual(cfg["basket_gate"], "confirm")


if __name__ == "__main__":
    unittest.main()
