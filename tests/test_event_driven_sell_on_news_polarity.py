"""재료 소멸 오발동 방지와 트래픽 폭증 방향성 보정."""

from __future__ import annotations

import re
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

from trading.event_driven_analyzer import (
    EventCalendar,
    EventDrivenAnalyzer,
    EventSchedule,
    EventTimelineScore,
    NewsTrafficScore,
    calculate_event_score,
    sell_on_news_reason,
)

CFG = {
    "enabled": True,
    "anticipation_days": 7,
    "released_window_days": 2,
    "exit_on_sell_news": True,
    "traffic_flow_min": 60,
    "traffic_surge_cap_pct": 15.0,
    "traffic_half_pct": 5.0,
    "sell_on_news_ignore_minor_regex": True,
    "sell_on_news_min_base_pts": 4,
    "sell_on_news_strong_supply_min": 75,
    "major_upcoming_min_pts": 6,
    "minor_exhausted_score": 40,
    "traffic_adverse_drop_pct": -3.0,
    "traffic_adverse_score": 20,
    "traffic_peak_min_gain_pct": 3.0,
}
TODAY = date(2026, 12, 23)
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002700-\U000027BF]")


def _sched(event_type: str, source: str, when: date | None = None) -> EventSchedule:
    return EventSchedule(event_type, f"{event_type} 일정", when or TODAY, "UPCOMING", source, TODAY)


def _analyzer() -> EventDrivenAnalyzer:
    return EventDrivenAnalyzer(CFG, EventCalendar(Path(tempfile.gettempdir()) / "unused-polarity.json"))


def _news(timeline=None, traffic=None):
    return SimpleNamespace(timeline=timeline, traffic=traffic)


class SellOnNewsPolarityTest(unittest.TestCase):
    def test_minor_regex_strong_supply_holds(self) -> None:
        tl = _analyzer().timeline([_sched("OTHER", "regex")], TODAY)
        self.assertTrue(tl.exhausted)
        self.assertEqual(tl.exhausted_source, "regex")
        news = _news(tl)
        self.assertEqual(sell_on_news_reason(news, supply_100=78, cfg=CFG), "")
        self.assertEqual(calculate_event_score(tl, None, supply_100=78, cfg=CFG).score, 40)

    def test_disclosure_earnings_still_sells(self) -> None:
        tl = _analyzer().timeline([_sched("EARNINGS", "disclosure")], TODAY)
        reason = sell_on_news_reason(_news(tl), supply_100=40, cfg=CFG)
        self.assertIn("D-Day", reason)
        self.assertEqual(calculate_event_score(tl, None, supply_100=40, cfg=CFG).score, 0)

    def test_minor_regex_weak_supply_sells(self) -> None:
        tl = _analyzer().timeline([_sched("OTHER", "regex")], TODAY)
        reason = sell_on_news_reason(_news(tl), supply_100=30, cfg=CFG)
        self.assertTrue(reason)
        self.assertIn("D-Day", reason)

    def test_major_upcoming_softens_exhausted_score(self) -> None:
        tl = _analyzer().timeline(
            [_sched("OTHER", "regex"), _sched("PIPELINE", "ai", TODAY + timedelta(days=2))],
            TODAY,
        )
        self.assertTrue(tl.exhausted)
        self.assertTrue(tl.has_major_upcoming)
        score = calculate_event_score(tl, None, supply_100=78, cfg=CFG).score
        self.assertNotEqual(score, 0)
        self.assertEqual(score, max(20, min(50, 25 + tl.upcoming_pts * 2)))

    def test_adverse_spike_is_not_full_score(self) -> None:
        spike = NewsTrafficScore(recent=12, mean=2.0, days=10, z=3.4, ratio=6.0, day_pct=-4.2, spike=True)
        out = calculate_event_score(None, spike, supply_100=80, day_change_pct=-4.2, cfg=CFG)
        self.assertEqual(out.score, 20)
        self.assertIn("악재", out.verdict)

    def test_peak_sell_held_before_gain(self) -> None:
        spike = NewsTrafficScore(recent=12, mean=2.0, days=10, z=3.4, ratio=6.0, day_pct=1.2, spike=True)
        reason = sell_on_news_reason(_news(traffic=spike), supply_100=40, day_change_pct=1.2, cfg=CFG)
        self.assertEqual(reason, "")

    def test_two_arg_call_and_none_safe(self) -> None:
        tl = EventTimelineScore(-10, True, "실적 발표 D-Day")
        self.assertEqual(sell_on_news_reason(_news(tl), supply_100=50), "실적 발표 D-Day")
        self.assertEqual(sell_on_news_reason(None, supply_100=None), "")
        self.assertEqual(calculate_event_score(None, None, cfg=CFG).score, 50)

    def test_reasons_have_no_emoji(self) -> None:
        tl = _analyzer().timeline([_sched("EARNINGS", "disclosure")], TODAY)
        spike = NewsTrafficScore(recent=12, mean=2.0, days=10, z=3.4, ratio=6.0, day_pct=-4.2, spike=True)
        texts = [
            sell_on_news_reason(_news(tl), supply_100=40, cfg=CFG),
            sell_on_news_reason(_news(traffic=spike), supply_100=80, day_change_pct=-4.2, cfg=CFG),
            calculate_event_score(None, spike, supply_100=80, day_change_pct=-4.2, cfg=CFG).verdict,
            tl.reason,
        ]
        for text in texts:
            self.assertIsNone(_EMOJI.search(text or ""))


if __name__ == "__main__":
    unittest.main()
