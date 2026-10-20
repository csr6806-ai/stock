"""종목 리포트 — 차트 4개 채점 항목·합산식, 환경·재료(섹터·시황·유동성·재료) 묶음 검증.
python -m unittest tests.test_report_sections"""

import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from trading.liquidity_score import score_liquidity
from trading.recm_scoring import CHART_ITEMS, chart_sections, score_chart_items
from trading.event_driven_analyzer import EventCatalystScore
from trading.report_format import _aux_lines, _chart_lines, _score_summary_lines, chart_total_line
from trading.stock_recommender import StockScore
from trading.total_score import calculate_total_score


def _daily(seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    n = 130
    close = pd.Series(300_000 + np.cumsum(rng.normal(-300, 6_000, n))).round(-2)
    return pd.DataFrame({
        "date": [f"2026{(i // 28) + 5:02d}{(i % 28) + 1:02d}" for i in range(n)],
        "open": close.shift(1).fillna(close.iloc[0]),
        "high": close * 1.015,
        "low": close * 0.985,
        "close": close,
        "volume": rng.integers(300_000, 600_000, n).astype(float),
        "trade_value": rng.integers(30_000, 50_000, n).astype(float),
    })


def _chart(daily: pd.DataFrame, plan_adjust: int = 0) -> StockScore:
    items = score_chart_items(daily, "pullback")
    chart = StockScore("000001", "테스트", chart_only=True)
    for attr, (score, detail) in items.items():
        setattr(chart, attr, score)
        chart.details[attr] = detail
    chart.chart_view = chart_sections(daily, "pullback", items=items)
    chart.plan_adjust = plan_adjust
    return chart


class ChartSectionTest(unittest.TestCase):
    def test_four_scored_items_each_end_with_calc(self) -> None:
        view = _chart(_daily()).chart_view
        self.assertEqual(list(view), [key for key, _ in CHART_ITEMS])
        for key, lines in view.items():
            self.assertTrue(lines[-1].startswith("점수 산출:"), key)
        self.assertTrue(any(line.startswith("볼린저") for line in view["chart"]))
        self.assertTrue(any(line.startswith("매물대") for line in view["chart"]))

    def test_total_line_matches_chart_score(self) -> None:
        for seed in (1, 3, 7, 11):
            chart = _chart(_daily(seed), plan_adjust=-10)
            br = calculate_total_score(chart.raw_total, 60)
            line = chart_total_line(chart)
            self.assertTrue(line.endswith(f"-> {br.chart_100}점"), line)

    def test_chart_lines_header_and_items(self) -> None:
        chart = _chart(_daily())
        br = calculate_total_score(chart.raw_total, 60)
        lines = _chart_lines(SimpleNamespace(chart=chart), br)
        self.assertEqual(lines[0], f"[차트 상세 분석: 차트 점수 {br.chart_100}점]")
        self.assertIn(f"1. 거래량 ({chart.volume}/5점)", lines)
        self.assertTrue(lines[-1].startswith("> 차트 점수:"))


class FoldTest(unittest.TestCase):
    def test_supply_and_chart_details_are_folded(self) -> None:
        from unittest import mock

        from trading import report_format as rf

        chart = _chart(_daily())
        br = calculate_total_score(chart.raw_total, 60)
        item = SimpleNamespace(
            chart=chart,
            data=SimpleNamespace(name="테스트"),
            sd=None,
            news=None,
            news_blocked=False,
            total=br.total,
            score_breakdown=lambda: br,
        )
        supply = ["[수급 상세 분석: 종합 60점]"] + [f"{i}. 영역{i} (+1): 근거" for i in range(1, 7)]
        with mock.patch.object(rf, "_supply_section_lines", return_value=supply):
            text = rf.format_total_item_report(1, item)
        self.assertEqual(text.count("<blockquote expandable>"), 3)
        supply_head = text.index("[수급 상세 분석")
        first_fold = text.index("<blockquote expandable>")
        self.assertLess(supply_head, first_fold)
        self.assertIn("6. 영역6", text[first_fold:text.index("</blockquote>")])
        chart_head = text.index("[차트 상세 분석")
        total_line = text.index("&gt; 차트 점수:")  # 합산식은 접지 않고 보임
        second_fold = text.index("<blockquote expandable>", chart_head)
        self.assertLess(chart_head, total_line)
        self.assertLess(total_line, second_fold)
        self.assertIn("1. 거래량", text[second_fold:])
        aux_head = text.index("[환경·재료 종합")
        aux_total = text.index("&gt; 환경·재료 점수:", aux_head)
        third_fold = text.index("<blockquote expandable>", aux_head)
        self.assertLess(aux_total, third_fold)
        self.assertIn("4. 재료·일정", text[third_fold:])


class AuxSectionTest(unittest.TestCase):
    def _item(self, **kw):
        chart = _chart(_daily())
        chart.liquidity = score_liquidity(_daily(), floor_mil=5000, strength_values=[108.0], spread_ticks=1)
        return SimpleNamespace(chart=chart, **kw)

    def test_four_items_and_rationale(self) -> None:
        item = self._item(catalyst=EventCatalystScore(100, "트래픽 폭증", ["일정: 없음", "점수 산출: 트래픽 폭증 -> 100점"]))
        br = calculate_total_score(item.chart.raw_total, 60, liquidity=item.chart.liquidity.total, event_catalyst=100)
        lines = _aux_lines(item, br)
        self.assertTrue(lines[0].startswith(f"[환경·재료 종합: {br.aux_100}점"))
        joined = "\n".join(lines)
        for head in ("1. 섹터", "2. 시황", "3. 유동성", "4. 재료·일정 (100점"):
            self.assertIn(head, joined)
        for label in ("거래대금 규모", "당일 페이스", "체결강도", "호가 스프레드"):
            self.assertIn(label, joined)
        self.assertTrue(lines[-1].endswith(f"총점 기여 {br.aux_points:.1f}점"))

    def test_without_news_is_neutral(self) -> None:
        item = self._item()
        br = calculate_total_score(item.chart.raw_total, 60)
        lines = _aux_lines(item, br)
        self.assertIn(" - news 옵션 미적용 -> 일정·트래픽 미분석, 중립 50점", lines)

    def test_summary_groups_aux_into_one_line(self) -> None:
        item = self._item()
        br = calculate_total_score(item.chart.raw_total, 30, sector_100=75)  # 본점 < 65 → Guard
        lines = _score_summary_lines(SimpleNamespace(chart=item.chart, total=br.total), br)
        self.assertEqual(len(lines), 5)  # 제목 · 수급 · 차트 · 환경·재료 · 합산
        self.assertIn("3. 환경·재료", lines[3])
        self.assertIn("섹터 방어 재배분", lines[1])


if __name__ == "__main__":
    unittest.main()
