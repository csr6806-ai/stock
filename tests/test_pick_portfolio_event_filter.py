"""nextday/morning pick — 보유·섹터·이벤트·시황 필터 단위 테스트."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading.kiwoom_tr_manager import FlowData
from trading.morning_pick import MorningItem, MorningResult, morning_blocks, run_morning
from trading.nextday_pick import (
    PickResult,
    _check_upcoming_events,
    _evaluate_regime,
    effective_ok_min_score,
    effective_top_n,
    filter_ranked_by_portfolio,
    pick_blocks,
    run_pick,
)
from trading.smart_score import SmartScore
from utils.tg_format import POSITIVE_MIN

_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U00002700-\U000027BF"
    "\U0001F600-\U0001F64F"
    "\U00002600-\U000026FF"
    "]+",
)


def _flow(code: str, name: str = "") -> FlowData:
    return FlowData(stk_cd=code, stk_nm=name or f"종목{code}")


def _score(total: int) -> SmartScore:
    return SmartScore(total=total, conclusion=f"{total}점", sections=[], factors=[])


def _ranked(*pairs: tuple[str, int, str]) -> list[tuple[FlowData, SmartScore]]:
    """(code, total, name) → ranked list."""
    return [(_flow(code, name), _score(total)) for code, total, name in pairs]


class PortfolioFilterTest(unittest.TestCase):
    def test_excludes_held_codes(self) -> None:
        ranked = _ranked(("A", 80, "알파"), ("B", 70, "베타"), ("C", 65, "감마"))
        kept, held, sector = filter_ranked_by_portfolio(
            ranked,
            held_codes={"A"},
            exclude_held=True,
            respect_sector_cap=False,
        )
        self.assertEqual([d.stk_cd for d, _ in kept], ["B", "C"])
        self.assertEqual(held, ["알파(A)"])
        self.assertEqual(sector, [])

    def test_sector_cap_with_held_and_picked(self) -> None:
        ranked = _ranked(
            ("N1", 90, "신규1"),
            ("N2", 85, "신규2"),
            ("N3", 80, "신규3"),
            ("X1", 75, "기타종목"),
        )
        sectors = {"N1": "반도체", "N2": "반도체", "N3": "반도체", "X1": ""}
        kept, held, excluded = filter_ranked_by_portfolio(
            ranked,
            held_codes=set(),
            held_sector_counts={"반도체": 2},
            exclude_held=False,
            respect_sector_cap=True,
            sector_max_count=3,
            sector_of=sectors.get,
        )
        codes = [d.stk_cd for d, _ in kept]
        self.assertIn("N1", codes)
        self.assertNotIn("N2", codes)
        self.assertNotIn("N3", codes)
        self.assertIn("X1", codes)  # 기타는 한도 미적용
        self.assertTrue(any("반도체" in s for s in excluded))
        self.assertEqual(held, [])

    def test_unknown_sector_never_blocked(self) -> None:
        ranked = _ranked(("U1", 80, "미상1"), ("U2", 70, "미상2"), ("U3", 60, "미상3"))
        kept, _, excluded = filter_ranked_by_portfolio(
            ranked,
            held_sector_counts={"기타": 10},
            respect_sector_cap=True,
            sector_max_count=1,
            sector_of=lambda _c: "기타",
        )
        self.assertEqual(len(kept), 3)
        self.assertEqual(excluded, [])


class EventCalendarTest(unittest.TestCase):
    def test_parses_matching_events(self) -> None:
        payload = {
            "macro": [
                {
                    "date": "2026-12-15",
                    "title": "FOMC 금리결정",
                    "event_type": "FOMC",
                    "status": "UPCOMING",
                    "impact": "HIGH",
                }
            ],
            "005930": [
                {
                    "date": "2026-12-15",
                    "title": "실적 발표",
                    "event_type": "EARNINGS",
                    "status": "UPCOMING",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "event_calendar.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            warnings = _check_upcoming_events(date(2026, 12, 15), path=path)
        self.assertTrue(any("FOMC" in w or "금리" in w for w in warnings))
        self.assertTrue(any(w.startswith("[HIGH]") for w in warnings))

    def test_missing_or_malformed_returns_empty(self) -> None:
        missing = Path(tempfile.gettempdir()) / "no_such_event_calendar_xyz.json"
        self.assertEqual(_check_upcoming_events(date(2026, 12, 15), path=missing), [])
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not-json", encoding="utf-8")
            self.assertEqual(_check_upcoming_events(date(2026, 12, 15), path=bad), [])


class RegimeTest(unittest.TestCase):
    def test_bear_raises_threshold_and_caps_top_n(self) -> None:
        markets = {"0": SimpleNamespace(risky=True, panic=False, state="Bear")}
        note, bear = _evaluate_regime(markets)
        self.assertTrue(bear)
        self.assertIn("약세", note)
        cfg = {
            "bear_regime_score_bonus": 10,
            "bear_regime_top_n_cap": 2,
            "event_calendar_enabled": True,
            "event_high_impact_top_n_cap": 2,
        }
        self.assertEqual(effective_ok_min_score(cfg, bear=True), POSITIVE_MIN + 10)
        self.assertEqual(effective_top_n(5, cfg, bear=True), 2)

    def test_morning_bear_watch_not_ok(self) -> None:
        item = MorningItem(_flow("005930", "삼성"), _score(65), ok_min_score=POSITIVE_MIN + 10)
        self.assertEqual(item.verdict[0], "[WATCH]")
        ok_item = MorningItem(_flow("005930", "삼성"), _score(65), ok_min_score=POSITIVE_MIN)
        self.assertEqual(ok_item.verdict[0], "[OK]")

    def test_fail_open_markets_none(self) -> None:
        note, bear = _evaluate_regime(None)
        self.assertEqual(note, "")
        self.assertFalse(bear)
        note2, bear2 = _evaluate_regime({})
        self.assertEqual(note2, "")
        self.assertFalse(bear2)


class RunPickIntegrationTest(unittest.TestCase):
    def _patch_pick(self, ranked_codes: list[tuple[str, str, int]], held: set[str] | None = None):
        stocks = [(c, n) for c, n, _ in ranked_codes]

        def fake_flow(host, code, name=""):
            data = _flow(code, name)
            data.investor = [SimpleNamespace()]  # has_any
            data.prices = [("20261212", 10000)]
            return data

        scores = {c: _score(t) for c, _, t in ranked_codes}

        def fake_score(data):
            return scores[data.stk_cd]

        pf = None
        if held is not None:
            positions = {
                code: SimpleNamespace(code=code, name=f"n{code}", evaluation=1_000_000)
                for code in held
            }
            pf = SimpleNamespace(
                positions=positions,
                market_assets=10_000_000,
                sector_groups=lambda: {},
            )

        return mock.patch.multiple(
            "trading.nextday_pick",
            fetch_condition_stocks=mock.Mock(return_value=stocks),
            fetch_flow_data=fake_flow,
            calculate_smart_score=fake_score,
            _portfolio_snapshot=mock.Mock(return_value=(held or set(), {}, {}, pf)),
            _swap_lines_for_pick=mock.Mock(return_value=[]),
        )

    def test_run_pick_excludes_held(self) -> None:
        codes = [("A001", "알파", 80), ("B002", "베타", 70), ("C003", "감마", 60)]
        with self._patch_pick(codes, held={"A001"}):
            with mock.patch(
                "trading.nextday_pick._pick_filter_cfg",
                return_value={
                    "exclude_held_in_pick": True,
                    "respect_sector_cap": False,
                    "event_calendar_enabled": False,
                    "event_high_impact_top_n_cap": 2,
                    "bear_regime_score_bonus": 10,
                    "bear_regime_top_n_cap": 2,
                },
            ):
                with mock.patch("trading.nextday_pick._sector_limits", return_value=(3, 30.0)):
                    with mock.patch(
                        "trading.market_analyzer.get_market_status", return_value={}
                    ):
                        with mock.patch(
                            "trading.nextday_pick._nextday_cfg",
                            return_value={"us_sector_enabled": False, "pick_history_log_enabled": False},
                        ):
                            result = run_pick("host", "0")
        self.assertEqual([d.stk_cd for d, _ in result.ranked], ["B002", "C003"])
        self.assertTrue(any("A001" in x for x in result.excluded_held))

    def test_fail_open_portfolio_exception(self) -> None:
        codes = [("A001", "알파", 80)]
        with mock.patch("trading.nextday_pick.fetch_condition_stocks", return_value=[("A001", "알파")]):
            with mock.patch(
                "trading.nextday_pick.fetch_flow_data",
                side_effect=lambda h, c, n="": (_flow(c, n), setattr(_flow(c, n), "investor", [1]) or _flow(c, n)),
            ):
                # simpler: build data with has_any
                data = _flow("A001", "알파")
                data.investor = [SimpleNamespace()]
                with mock.patch("trading.nextday_pick.fetch_flow_data", return_value=data):
                    with mock.patch(
                        "trading.nextday_pick.calculate_smart_score", return_value=_score(80)
                    ):
                        with mock.patch(
                            "trading.market_analyzer.get_market_status", return_value={}
                        ):
                            with mock.patch(
                                "trading.portfolio_manager.try_portfolio",
                                side_effect=RuntimeError("boom"),
                            ):
                                with mock.patch(
                                    "trading.nextday_pick._pick_filter_cfg",
                                    return_value={
                                        "exclude_held_in_pick": True,
                                        "respect_sector_cap": True,
                                        "event_calendar_enabled": False,
                                        "event_high_impact_top_n_cap": 2,
                                        "bear_regime_score_bonus": 10,
                                        "bear_regime_top_n_cap": 2,
                                    },
                                ):
                                    with mock.patch(
                                        "trading.nextday_pick._swap_lines_for_pick",
                                        return_value=[],
                                    ):
                                        with mock.patch(
                                            "trading.nextday_pick._nextday_cfg",
                                            return_value={
                                                "us_sector_enabled": False,
                                                "pick_history_log_enabled": False,
                                            },
                                        ):
                                            result = run_pick("host", "0")
        self.assertEqual(len(result.ranked), 1)
        self.assertEqual(result.excluded_held, [])


class RunMorningBearTest(unittest.TestCase):
    def test_bear_caps_and_watch(self) -> None:
        pick = PickResult(
            cond_seq="0",
            cond_name="테스트",
            found=2,
            ranked=[(_flow("X1", "엑스"), _score(65)), (_flow("Y1", "와이"), _score(80))],
            markets={"0": SimpleNamespace(risky=True, panic=False, state="Bear")},
            regime_note="약세/패닉 국면: 추천 기준 +10점 상향 및 추천 수 상한 제한",
            ok_min_score=POSITIVE_MIN + 10,
            event_warnings=[],
            effective_top_n=2,
        )
        with mock.patch("trading.morning_pick.run_pick", return_value=pick):
            with mock.patch(
                "trading.morning_pick._pick_filter_cfg",
                return_value={
                    "exclude_held_in_pick": True,
                    "respect_sector_cap": True,
                    "event_calendar_enabled": True,
                    "event_high_impact_top_n_cap": 2,
                    "bear_regime_score_bonus": 10,
                    "bear_regime_top_n_cap": 2,
                },
            ):
                with mock.patch("trading.morning_pick.classify_by_gap") as gap_mock:
                    gap_mock.return_value = SimpleNamespace(deferred=[], immediate=[])
                    with mock.patch(
                        "trading.morning_pick._swap_lines_for_morning", return_value=[]
                    ):
                        result = run_morning("host", "0", top_n=5)
        self.assertEqual(result.top_n, 2)
        self.assertEqual(result.ok_min_score, 70)
        by_code = {i.data.stk_cd: i for i in result.items}
        self.assertEqual(by_code["X1"].verdict[0], "[WATCH]")
        self.assertEqual(by_code["Y1"].verdict[0], "[OK]")


class ReportFormatTest(unittest.TestCase):
    def test_pick_and_morning_blocks_no_emoji(self) -> None:
        result = PickResult(
            cond_seq="0",
            cond_name="조건",
            found=1,
            ranked=[(_flow("005930", "삼성전자"), _score(72))],
            excluded_held=["보유(000001)"],
            excluded_sector=["섹터초과(000002)[반도체]"],
            event_warnings=["[HIGH] FOMC (2026-12-15)"],
            regime_note="약세/패닉 국면: 추천 기준 +10점 상향 및 추천 수 상한 제한",
            effective_top_n=2,
        )
        with mock.patch(
            "trading.nextday_pick.format_gap_filter_report",
            return_value="갭 요약",
        ):
            with mock.patch(
                "trading.nextday_pick.score_breakdown_lines", return_value=["* 구성: 테스트"]
            ):
                with mock.patch("trading.nextday_pick.support_watch", return_value=""):
                    blocks = pick_blocks(result, top_n=3)
        text = "\n".join(blocks)
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("* 시황/이벤트:", text)
        self.assertIn("* 사전 제외:", text)
        self.assertIn("> 참고:", text)
        self.assertIsNone(_EMOJI_RE.search(text))

        morning = MorningResult(
            cond_seq="0",
            cond_name="조건",
            found=1,
            items=[MorningItem(_flow("005930", "삼성전자"), _score(72), ok_min_score=70)],
            top_n=2,
            excluded_held=["보유(000001)"],
            excluded_sector=[],
            event_warnings=["[HIGH] FOMC (2026-12-15)"],
            regime_note="약세/패닉 국면: 추천 기준 +10점 상향 및 추천 수 상한 제한",
            ok_min_score=70,
        )
        with mock.patch(
            "trading.morning_pick.format_gap_filter_report",
            return_value="갭 요약",
        ):
            with mock.patch(
                "trading.nextday_pick.score_breakdown_lines", return_value=["* 구성: 테스트"]
            ):
                with mock.patch("trading.nextday_pick.support_watch", return_value=""):
                    m_blocks = morning_blocks(morning)
        m_text = "\n".join(m_blocks)
        self.assertIn("====================", m_text)
        self.assertIn("[1]", m_text)
        self.assertIn("* 시황/이벤트:", m_text)
        self.assertIsNone(_EMOJI_RE.search(m_text))


if __name__ == "__main__":
    unittest.main()
