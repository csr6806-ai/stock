"""이벤트 일정·재료 소멸·뉴스 트래픽 검증.  python -m unittest tests.test_event_driven"""

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from api.news_crawler import NewsItem
from trading import total_score as ts
from trading.ai_news_analyzer import NewsPoint, NewsScore, combine_total
from trading.event_driven_analyzer import (
    STATUS_RELEASED,
    STATUS_UPCOMING,
    EventCalendar,
    EventDrivenAnalyzer,
    EventSchedule,
    EventTimelineScore,
    NewsTrafficScore,
    ScheduleExtractor,
    calculate_event_score,
    find_date,
    merge_schedules,
)
from trading.recm_sell_scoring import SellOpportunity, apply_event_exit

CFG = {
    "enabled": True,
    "anticipation_days": 14,
    "released_window_days": 2,
    "exit_on_sell_news": True,
    "exit_thirds": 1,
    "traffic_baseline_days": 20,
    "traffic_min_recent": 5,
    "traffic_min_ratio": 3.0,
    "traffic_min_z": 2.0,
    "traffic_surge_cap_pct": 15.0,
    "traffic_half_pct": 5.0,
    "traffic_flow_min": 60,
}
TODAY = date(2026, 10, 19)
NOW = datetime(2026, 10, 19, 11, 0)


def _sched(event_type: str, when: date | None, status: str, *, anticipated: bool = False, source: str = "ai"):
    return EventSchedule(event_type, f"{event_type} 일정", when, status, source, TODAY, anticipated=anticipated)


class DateExtractionTest(unittest.TestCase):
    def test_absolute_and_month_day(self) -> None:
        self.assertEqual(find_date("2026.10.24 실적 발표", TODAY)[0], date(2026, 10, 24))
        self.assertEqual(find_date("오는 10월 24일 발표 예정", TODAY)[0], date(2026, 10, 24))

    def test_year_rollover(self) -> None:
        self.assertEqual(find_date("1월 15일 FDA 결정", date(2026, 11, 20))[0], date(2027, 1, 15))

    def test_relative_word_uses_article_date(self) -> None:
        self.assertEqual(find_date("내일 임상 결과 발표", date(2026, 10, 17))[0], date(2026, 10, 18))


class ExtractorTest(unittest.TestCase):
    def test_upcoming_needs_schedule_words(self) -> None:
        at = datetime(2026, 10, 17, 9, 0)
        items = [
            NewsItem("뉴스", "A사, 10월 24일 FDA 허가 결정 앞두고 주목", at),
            NewsItem("뉴스", "오늘의 특징주 B사 수주 기대감", at),  # 예정 어휘 없음 → 제외
        ]
        out = ScheduleExtractor.from_news(items, TODAY)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0].event_type, out[0].date, out[0].status), ("PIPELINE", date(2026, 10, 24), STATUS_UPCOMING))

    def test_disclosure_released(self) -> None:
        items = [NewsItem("공시", "연결재무제표기준영업(잠정)실적(공정공시)", datetime(2026, 10, 18, 16, 0))]
        out = ScheduleExtractor.from_disclosures(items, TODAY)
        self.assertEqual((out[0].event_type, out[0].status, out[0].date), ("EARNINGS", STATUS_RELEASED, date(2026, 10, 18)))

    def test_ai_rows_require_date(self) -> None:
        rows = [
            {"title": "3분기 실적 발표", "event_type": "EARNINGS", "date": "2026-10-23", "status": "UPCOMING"},
            {"title": "4분기 중 계약", "event_type": "CONTRACT", "date": "", "status": "UPCOMING"},
        ]
        self.assertEqual([s.title for s in ScheduleExtractor.from_ai(rows, TODAY)], ["3분기 실적 발표"])


class MergeTest(unittest.TestCase):
    def test_release_marks_tracked_event_anticipated(self) -> None:
        upcoming = _sched("EARNINGS", date(2026, 10, 20), STATUS_UPCOMING)
        released = _sched("EARNINGS", date(2026, 10, 19), STATUS_RELEASED, source="disclosure")
        merged = merge_schedules([upcoming], [released], TODAY)
        self.assertEqual(len(merged), 1)
        self.assertTrue(merged[0].anticipated)

    def test_unannounced_release_not_anticipated(self) -> None:
        merged = merge_schedules([], [_sched("CONTRACT", TODAY, STATUS_RELEASED)], TODAY)
        self.assertFalse(merged[0].anticipated)

    def test_calendar_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cal = EventCalendar(Path(tmp) / "cal.json")
            cal.merge("000001", [_sched("PIPELINE", date(2026, 10, 25), STATUS_UPCOMING)], TODAY)
            self.assertEqual(cal.get("000001")[0].date, date(2026, 10, 25))


class TimelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.an = EventDrivenAnalyzer(CFG, EventCalendar(Path(tempfile.gettempdir()) / "unused.json"))

    def test_anticipation_bonus(self) -> None:
        near = self.an.timeline([_sched("PIPELINE", TODAY + timedelta(days=2), STATUS_UPCOMING)], TODAY)
        self.assertEqual((near.score, near.exhausted), (10, False))
        far = self.an.timeline([_sched("EARNINGS", TODAY + timedelta(days=10), STATUS_UPCOMING)], TODAY)
        self.assertEqual(far.score, round(6 * 0.4))
        beyond = self.an.timeline([_sched("EARNINGS", TODAY + timedelta(days=30), STATUS_UPCOMING)], TODAY)
        self.assertEqual(beyond.score, 0)

    def test_d_day_is_exhausted(self) -> None:
        out = self.an.timeline([_sched("EARNINGS", TODAY, STATUS_UPCOMING)], TODAY)
        self.assertTrue(out.exhausted)
        self.assertEqual(out.score, -10)

    def test_released_only_if_anticipated(self) -> None:
        yesterday = TODAY - timedelta(days=1)
        self.assertTrue(self.an.timeline([_sched("PIPELINE", yesterday, STATUS_RELEASED, anticipated=True)], TODAY).exhausted)
        self.assertFalse(self.an.timeline([_sched("PIPELINE", yesterday, STATUS_RELEASED)], TODAY).exhausted)

    def test_old_release_outside_window(self) -> None:
        old = _sched("EARNINGS", TODAY - timedelta(days=5), STATUS_RELEASED, anticipated=True)
        self.assertFalse(self.an.timeline([old], TODAY).exhausted)


class TrafficTest(unittest.TestCase):
    def setUp(self) -> None:
        self.an = EventDrivenAnalyzer(CFG, EventCalendar(Path(tempfile.gettempdir()) / "unused.json"))
        # 기준선: 지난 10일 하루 1~3건 / 최근 24시간 12건
        base = [NOW - timedelta(days=d, hours=h) for d in range(2, 12) for h in range(1 + d % 3)]
        recent = [NOW - timedelta(hours=h) for h in range(12)]
        self.stamps = base + recent

    def test_spike_detected(self) -> None:
        out = self.an.traffic(self.stamps, NOW, 2.0, complete=True)
        self.assertTrue(out.spike)
        self.assertGreaterEqual(out.ratio, 3.0)

    def test_insufficient_baseline(self) -> None:
        heavy = [NOW - timedelta(minutes=10 * i) for i in range(190)]  # 32시간치에서 수집 상한
        out = self.an.traffic(heavy, NOW, 1.0, complete=False)
        self.assertFalse(out.spike)
        self.assertIn("기준선 부족", out.note)


class EventCatalystScoreTest(unittest.TestCase):
    SPIKE = dict(recent=12, mean=2.0, days=10, z=5.0, ratio=6.0, spike=True)

    def test_neutral_when_no_signal(self) -> None:
        self.assertEqual(calculate_event_score(None, None, supply_100=70, cfg=CFG).score, 50)

    def test_sell_on_news_is_zero(self) -> None:
        tl = EventTimelineScore(-10, True, "실적 발표 10/19 D-Day")
        spike = NewsTrafficScore(day_pct=2.0, **self.SPIKE)
        self.assertEqual(calculate_event_score(tl, spike, supply_100=80, cfg=CFG).score, 0)

    def test_anticipation(self) -> None:
        tl = EventTimelineScore(10, False, "임상·허가 D-2 기대감")
        self.assertEqual(calculate_event_score(tl, None, cfg=CFG).score, 100)
        tl = EventTimelineScore(4, False, "실적 발표 D-6 기대감")
        self.assertEqual(calculate_event_score(tl, None, cfg=CFG).score, 70)

    def test_spike_full_needs_strong_flow(self) -> None:
        spike = NewsTrafficScore(day_pct=2.0, **self.SPIKE)
        self.assertEqual(calculate_event_score(None, spike, supply_100=70, cfg=CFG).score, 100)
        self.assertEqual(calculate_event_score(None, spike, supply_100=40, cfg=CFG).score, 75)

    def test_chase_guard_and_half(self) -> None:
        surged = NewsTrafficScore(day_pct=16.0, **self.SPIKE)
        out = calculate_event_score(None, surged, supply_100=90, cfg=CFG)
        self.assertEqual(out.score, 0)
        self.assertIn("추격 방지", out.verdict)
        up = NewsTrafficScore(day_pct=7.0, **self.SPIKE)
        self.assertEqual(calculate_event_score(None, up, supply_100=90, cfg=CFG).score, 75)

    def test_lines_end_with_calc(self) -> None:
        out = calculate_event_score(None, None, cfg=CFG)
        self.assertTrue(out.lines[-1].startswith("점수 산출:"))


class TrafficCacheTest(unittest.TestCase):
    def test_ttl_and_prune(self) -> None:
        from api.news_crawler import TrafficCache

        cache = TrafficCache(ttl_sec=600)
        now = datetime.now()
        cache.put("000001", [now - timedelta(days=30), now - timedelta(hours=1)], True, now=1000.0)
        stamps, complete = cache.get("000001", 20, now=1100.0)
        self.assertEqual(len(stamps), 1)  # 기준 기간(20일)보다 오래된 시각은 버림
        self.assertTrue(complete)
        self.assertIsNone(cache.get("000001", 20, now=1700.0))  # TTL 경과 → 재수집


class NewsScoreIntegrationTest(unittest.TestCase):
    def _news(self) -> NewsScore:
        n = NewsScore("000001", "테스트")
        n.good = [NewsPoint("수주", 12)]
        n.bad = [NewsPoint("소송", -4)]
        return n

    def test_sell_on_news_drops_good_keeps_bad(self) -> None:
        n = self._news()
        self.assertEqual(n.news_score, 8)
        n.timeline = EventTimelineScore(-10, True, "실적 발표 10/19 D-Day")
        self.assertEqual(n.news_score, -4)
        self.assertEqual(n.catalyst(80).score, 0)

    def test_catalyst_enters_total_at_event_weight(self) -> None:
        n = self._news()
        n.timeline = EventTimelineScore(10, False, "임상·허가 D-2 기대감")
        self.assertEqual(combine_total(60, n), 60 + 8)  # 뉴스 감성 보정만 (재료는 가중 카테고리)
        with mock.patch("trading.event_driven_analyzer._event_cfg", return_value=dict(CFG)):
            cat = n.catalyst(70).score
        kw = dict(sector_100=50, market_100=50, liquidity=50)
        hi = ts.calculate_total_score(70, 70, event_catalyst=cat, **kw)
        lo = ts.calculate_total_score(70, 70, event_catalyst=0, **kw)
        self.assertEqual(cat, 100)
        self.assertAlmostEqual(hi.weighted - lo.weighted, 100 * ts.W_EVENT)


class EventExitTriggerTest(unittest.TestCase):
    def test_low_score_holding_gets_one_third(self) -> None:
        opp = SellOpportunity("000001", "테스트", price=10_000, avg_price=9_000)
        self.assertEqual(opp.verdict, "안정 보유")
        news = NewsScore("000001", timeline=EventTimelineScore(-10, True, "임상·허가 10/18 결과 발표"))
        with mock.patch("utils.settings.get_event_driven", return_value=dict(CFG)):
            apply_event_exit(opp, news)
        self.assertEqual(opp.verdict, "비중 축소")
        self.assertEqual(opp.sell_thirds, 1)
        self.assertTrue(any(s.key == "event_exit" and s.shown for s in opp.risk))

    def test_disabled_setting_skips(self) -> None:
        opp = SellOpportunity("000001", "테스트", price=10_000, avg_price=9_000)
        news = NewsScore("000001", timeline=EventTimelineScore(-10, True, "D-Day"))
        with mock.patch("utils.settings.get_event_driven", return_value={**CFG, "exit_on_sell_news": False}):
            apply_event_exit(opp, news)
        self.assertEqual(opp.verdict, "안정 보유")


class EvaluateTest(unittest.TestCase):
    def test_evaluate_fills_news_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            an = EventDrivenAnalyzer(CFG, EventCalendar(Path(tmp) / "cal.json"))
            score = NewsScore("000001", "테스트")
            score.ai_schedules = [
                {"title": "FDA 허가 결정", "event_type": "PIPELINE", "date": "2026-10-21", "status": "UPCOMING"}
            ]
            bundle = SimpleNamespace(news=[], disclosures=[], profile=SimpleNamespace(day_pct=1.0))
            an.evaluate(score, bundle, ([], True), now=NOW)
            self.assertEqual(score.timeline.score, 10)
            self.assertIsNotNone(score.traffic)


if __name__ == "__main__":
    unittest.main()
