"""watch Gemini WG1 CIO · WG2 soft-exit · WG3 hygiene.  python -m unittest tests.test_watch_gemini_wg123"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.expert_review import ExpertVerdict, ReviewResult
from trading.external_exit_pending import SoftExitItem, extract_soft_exits, format_ack
from trading.watch_cio import apply_watch_cio


class WatchCioTest(unittest.TestCase):
    def test_advisory_notes(self) -> None:
        chart_a = SimpleNamespace(code="A", name="가", raw_total=50)
        chart_b = SimpleNamespace(code="B", name="나", raw_total=40)
        sd = SimpleNamespace(total=60)
        items = [
            SimpleNamespace(chart=chart_a, sd=sd, total=70),
            SimpleNamespace(chart=chart_b, sd=sd, total=55),
        ]
        total = SimpleNamespace(ranked=items)
        screen = SimpleNamespace(
            total=total,
            include_all=False,
            cio_review=None,
            cio_notes={},
            cio_summary="",
        )
        review = ReviewResult(
            verdicts={
                "A": ExpertVerdict("A", "APPROVE", 80, "통과"),
                "B": ExpertVerdict("B", "REJECT", 70, "추격"),
            }
        )
        with (
            mock.patch("utils.settings.get_watch_settings", return_value={
                "gemini_cio": "advisory",
                "cio_top_n": 5,
                "min_score": 60,
            }),
            mock.patch("trading.watch_cio.review_orders", return_value=review),
        ):
            apply_watch_cio(screen)
        self.assertIn("APPROVE", screen.cio_notes["A"])
        self.assertIn("REJECT", screen.cio_notes["B"])
        self.assertIn("advisory", screen.cio_summary)

    def test_rerank_puts_approve_first(self) -> None:
        chart_a = SimpleNamespace(code="A", name="가", raw_total=50)
        chart_b = SimpleNamespace(code="B", name="나", raw_total=40)
        sd = SimpleNamespace(total=60)
        a = SimpleNamespace(chart=chart_a, sd=sd, total=55)
        b = SimpleNamespace(chart=chart_b, sd=sd, total=70)
        total = SimpleNamespace(ranked=[a, b])
        screen = SimpleNamespace(total=total, include_all=False, cio_review=None, cio_notes={}, cio_summary="")
        review = ReviewResult(
            verdicts={
                "A": ExpertVerdict("A", "APPROVE", 80, "ok"),
                "B": ExpertVerdict("B", "REJECT", 70, "no"),
            }
        )
        with (
            mock.patch("utils.settings.get_watch_settings", return_value={
                "gemini_cio": "rerank",
                "cio_top_n": 5,
                "min_score": 60,
            }),
            mock.patch("trading.watch_cio.review_orders", return_value=review),
        ):
            apply_watch_cio(screen)
        self.assertEqual(screen.total.ranked[0].chart.code, "A")


class SoftExitTest(unittest.TestCase):
    def test_extract_by_name(self) -> None:
        holding = SimpleNamespace(code="005930", name="삼성전자")
        pos = SimpleNamespace(holding=holding, return_pct=-6.5)
        row = SimpleNamespace(position=pos)
        diagnosis = SimpleNamespace(
            bullets=["[매도] 삼성전자 전량 — 골든타임", "[보유] 관망", "[비중축소] 없는종목"]
        )
        analysis = SimpleNamespace(rows=[row], diagnosis=diagnosis)
        items = extract_soft_exits(analysis)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].code, "005930")
        self.assertEqual(items[0].tag, "[매도]")
        text = format_ack(SimpleNamespace(account="한투"), items)
        self.assertIn("HTS", text)


class HygieneSettingsTest(unittest.TestCase):
    def test_watch_settings_keys(self) -> None:
        from utils.settings import get_watch_settings

        cfg = get_watch_settings()
        self.assertEqual(cfg["gemini_cio"], "advisory")
        self.assertEqual(cfg["hygiene"], "propose")
        self.assertGreaterEqual(cfg["cio_top_n"], 1)


if __name__ == "__main__":
    unittest.main()
