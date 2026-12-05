"""market_analyzer 임계값 외부화 · market_analysis 별칭 · Settings fallback."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from utils import config_loader as cl


class MarketAnalysisParamsTest(unittest.TestCase):
    def test_get_market_analysis_params_has_keys(self) -> None:
        from utils.settings import get_market_analysis_params

        cfg = get_market_analysis_params()
        self.assertIn("TREND_UP_PTS", cfg)
        self.assertIn("OVERSOLD_GAP_PCT", cfg)
        self.assertIn("PANIC_TOTAL_CAP", cfg)

    def test_market_analysis_alias_overrides(self) -> None:
        import trading.market_analyzer as ma

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scoring_params.json"
            path.write_text(
                json.dumps(
                    {
                        "market_analyzer": {"TREND_UP_PTS": 10},
                        "market_analysis": {"TREND_UP_PTS": 12},
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(cl, "PARAMS_FILE", path):
                # re-bind only via reload on existing registry
                before = ma.TREND_UP_PTS
                cl.reload_params()
                self.assertEqual(ma.TREND_UP_PTS, 12)
                # restore
                path.write_text(json.dumps({"market_analyzer": {"TREND_UP_PTS": before}}), encoding="utf-8")
                cl.reload_params()

    def test_same_section_alias(self) -> None:
        self.assertTrue(cl.same_section("market_analyzer", "market_analysis"))
        self.assertTrue(cl.same_section("market_analysis", "market"))

    def test_analyzer_loads_params(self) -> None:
        from trading.market_analyzer import MarketAnalyzer, PARAM_KEYS

        a = MarketAnalyzer(cache_sec=1)
        self.assertTrue(a.params)
        for k in ("TREND_UP_PTS", "OVERSOLD_GAP_PCT"):
            self.assertIn(k, a.params)
        self.assertGreaterEqual(len(a.params), len(PARAM_KEYS) - 2)  # FLOW_* derived optional

    def test_fallback_on_settings_error(self) -> None:
        from trading.market_analyzer import MarketAnalyzer, TREND_UP_PTS

        with mock.patch(
            "utils.settings.get_market_analysis_params",
            side_effect=RuntimeError("boom"),
        ):
            a = MarketAnalyzer(cache_sec=1)
        self.assertEqual(a.params.get("TREND_UP_PTS"), TREND_UP_PTS)


class SectorRotationReviewTest(unittest.TestCase):
    def test_sector_lines_buckets(self) -> None:
        from datetime import datetime

        from trading.trade_review import RoundTrip, TradeReview, sector_rotation_lines

        def trip(name, sector_score, pnl_pct, total=70, exit_sector=None, sector_name="반도체"):
            exit_sc = {"섹터": exit_sector} if exit_sector is not None else {}
            t = RoundTrip(
                name,
                1,
                datetime(2026, 11, 1, 10, 0),
                10000,
                datetime(2026, 11, 5, 14, 0),
                int(10000 * (1 + pnl_pct / 100)),
                "auto_buy",
                "auto_sell",
                code="005930",
                entry_scores={"종합": total, "섹터": sector_score},
                exit_scores=exit_sc,
                sector_name=sector_name,
            )
            return t

        review = TradeReview(
            datetime(2026, 11, 1).date(),
            datetime(2026, 11, 30).date(),
            "paper",
            trips=[
                trip("A", 85, 5.0, total=90),
                trip("B", 85, -2.0, total=70, sector_name="반도체"),
                trip("C", 60, 1.0, total=65, sector_name="바이오"),
                trip("D", 40, -3.0, total=55, sector_name="게임"),
                trip("E", 90, -1.0, total=88, exit_sector=70, sector_name="2차전지"),
                trip("F", 90, 3.0, total=80, exit_sector=92, sector_name="2차전지"),
            ],
        )
        lines = sector_rotation_lines(review)
        text = "\n".join(lines)
        self.assertIn("[11]", text)
        self.assertIn("주도 섹터(80+)", text)
        self.assertIn("순환매(50-79)", text)
        self.assertIn("섹터 이탈(50미만)", text)
        self.assertIn("섹터 점수-수익률 상관계수", text)
        self.assertIn("섹터 피크 후 청산 지연 감점", text)
        self.assertNotIn("😀", text)


if __name__ == "__main__":
    unittest.main()
