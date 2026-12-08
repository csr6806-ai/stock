"""auto buy A7 SKIP요약 · A8 근접완화 · A9 WAIT→½.  python -m unittest tests.test_auto_buy_a789"""

from __future__ import annotations

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from trading import entry_guard as eg
from trading.auto_buy import BuyCandidate, skip_bucket, skip_tip, summarize_skips
from trading.auto_gemini import apply_buy_timing_gate


def _daily(avg_mil: float, today_mil: float | None = None) -> pd.DataFrame:
    today = datetime.now().strftime("%Y%m%d")
    rows = [{"date": f"202601{i:02d}", "trade_value": avg_mil} for i in range(1, 21)]
    rows.append({"date": today, "trade_value": today_mil if today_mil is not None else avg_mil})
    return pd.DataFrame(rows)


class BriefFullTest(unittest.TestCase):
    def test_brief_lists_all_fails(self) -> None:
        gr = eg.GuardResult("A", "가", 1000, eg.SOURCE_AUTO)
        gr.checks = [
            eg.GuardCheck("liquidity", "유동성", False, "14억"),
            eg.GuardCheck("book", "호가", False, "7틱"),
            eg.GuardCheck("plan", "계획", False, "RR1.4"),
            eg.GuardCheck("volume", "거래량", False, "0.1배"),
        ]
        brief = gr.brief
        self.assertIn("유동성", brief)
        self.assertIn("호가", brief)
        self.assertIn("계획", brief)
        self.assertIn("거래량", brief)
        self.assertNotIn("외 ", brief)


class NearMissTest(unittest.TestCase):
    def test_liquidity_near_miss_soft(self) -> None:
        cfg = {
            "min_avg_value_kospi_mil": 1500,
            "min_avg_value_kosdaq_mil": 500,
            "min_value_pace": 0.5,
            "near_miss_soften": True,
            "liquidity_near_miss_pct": 0.1,
        }
        # 14억 = 1400 mil, floor 1500 → 6.7% short → soft
        daily = _daily(1400, today_mil=1400)
        check = eg.check_liquidity(daily, "0", datetime(2026, 3, 2, 14, 0), cfg)
        self.assertTrue(check.ok)
        self.assertIn("매수 차단 없음", check.detail)

    def test_liquidity_far_still_pass(self) -> None:
        cfg = {
            "min_avg_value_kospi_mil": 1500,
            "min_avg_value_kosdaq_mil": 500,
            "min_value_pace": 0.5,
            "near_miss_soften": True,
            "liquidity_near_miss_pct": 0.1,
        }
        daily = _daily(1000, today_mil=1000)
        check = eg.check_liquidity(daily, "0", datetime(2026, 3, 2, 14, 0), cfg)
        self.assertTrue(check.ok)
        self.assertFalse(check.severe)

    def test_rr_near_miss_soft(self) -> None:
        cfg = {
            "plan_max_premium_pct": 2.0,
            "min_rr": 1.5,
            "rr_strict": False,
            "near_miss_soften": True,
            "rr_near_miss": 0.2,
        }
        # price 100, stop 90, target 114 → rr = 14/10 = 1.4
        plan = {"entry": 100, "stop": 90, "target": 114}
        check = eg.check_plan(plan, 100, cfg)
        self.assertTrue(check.ok)
        self.assertTrue(check.soft)


def _cand(rank: int, code: str, name: str, score: int, **kw) -> BuyCandidate:
    return BuyCandidate(rank, code, name, score, 60, 100.0, 9000, **kw)


class SkipSummaryTest(unittest.TestCase):
    def test_buckets(self) -> None:
        self.assertEqual(skip_bucket("진입 필터 차단 — x"), "진입필터")
        self.assertEqual(skip_bucket("AI REJECT — no"), "AI게이트")
        self.assertEqual(skip_bucket("AI 타이밍 WAIT — wait"), "AI타이밍")
        self.assertEqual(skip_bucket("AI 바스켓 skip — sec"), "AI바스켓")

    def test_summarize(self) -> None:
        rows = [
            _cand(1, "A", "가", 79, skip="진입 필터 차단 — 호가"),
            _cand(2, "B", "나", 74, skip="AI 타이밍 WAIT — rr"),
            _cand(3, "C", "다", 53, skip="AI REJECT — x"),
            _cand(4, "D", "라", 53, skip="AI 바스켓 skip — y"),
            _cand(5, "E", "마", 80, ord_no="1", qty=1),
        ]
        text = summarize_skips(rows)
        self.assertIn("진입필터 1", text)
        self.assertIn("AI타이밍 1", text)
        self.assertIn("AI게이트 1", text)
        self.assertIn("AI바스켓 1", text)

    def test_tip_mentions_min_score(self) -> None:
        result = SimpleNamespace(
            ranked=[_cand(1, "A", "가", 51, skip="AI REJECT — x")],
            min_score=50,
        )
        tip = skip_tip(result)
        self.assertIn("auto score 60", tip)


class TimingWaitSoftenTest(unittest.TestCase):
    def test_wait_becomes_half(self) -> None:
        from trading.auto_buy import AutoBuyResult

        c = _cand(1, "000080", "하이트", 74)
        result = AutoBuyResult(1_000_000, "0", 50)
        result.ranked = [c]
        cfg = {
            "buy_timing": "confirm",
            "auto_place_above": 65,
            "timing_wait_soften": True,
        }
        fake = '[{"code":"000080","action":"WAIT","rationale":"손익비 낮음"}]'
        with (
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch("trading.auto_gemini.extract_text", return_value=(fake, None)),
        ):
            apply_buy_timing_gate(result, cfg)
        self.assertFalse(c.skip)
        self.assertAlmostEqual(c.gemini_scale, 0.5)
        self.assertIn("WAIT→½", c.note)
        self.assertIn("WAIT→½", result.timing_gate_summary)

    def test_wait_hard_when_soften_off(self) -> None:
        from trading.auto_buy import AutoBuyResult

        c = _cand(1, "000080", "하이트", 74)
        result = AutoBuyResult(1_000_000, "0", 50)
        result.ranked = [c]
        cfg = {"buy_timing": "confirm", "auto_place_above": 65, "timing_wait_soften": False}
        fake = '[{"code":"000080","action":"WAIT","rationale":"대기"}]'
        with (
            mock.patch("trading.auto_gemini.post_gemini", return_value=({}, None)),
            mock.patch("trading.auto_gemini.extract_text", return_value=(fake, None)),
        ):
            apply_buy_timing_gate(result, cfg)
        self.assertIn("WAIT", c.skip)


if __name__ == "__main__":
    unittest.main()
