"""워치리스트 하이진 룰 필터 · AI 폴백 단위 테스트."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from unittest import mock

from trading.watchlist_hygiene import (
    HygieneDecision,
    build_rule_hygiene_decisions,
    format_hygiene,
    run_hygiene,
)
from trading.watchlist_manager import WatchItem, days_since_added
from trading.portfolio_advisor import AdvisorResult


NOW = datetime(2026, 12, 10, 16, 0, 0)


def _item(code: str, name: str, days_ago: int) -> WatchItem:
    added = (NOW - timedelta(days=days_ago)).isoformat(timespec="seconds")
    return WatchItem(code=code, name=name, added_at=added)


CFG = {
    "prune_below_score": 40,
    "hygiene_max_names": 40,
    "hygiene_stale_days": 14,
    "hygiene_protect_held": True,
    "hygiene_protect_gap_queue": True,
    "hygiene_fallback_on_ai_error": True,
    "hygiene": "propose",
}


class DaysSinceAddedTest(unittest.TestCase):
    def test_missing_added_at_is_zero(self) -> None:
        self.assertEqual(days_since_added(WatchItem("005930", "삼성", ""), now=NOW), 0)

    def test_days(self) -> None:
        self.assertEqual(days_since_added(_item("005930", "삼성", 16), now=NOW), 16)


class BuildRuleHygieneTest(unittest.TestCase):
    def test_protected_never_pruned(self) -> None:
        items = [_item("005930", "삼성전자", 30)]
        scores = {"005930": 10}
        decisions = build_rule_hygiene_decisions(
            items, scores, {"005930"}, CFG, now=NOW
        )
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0].action, "KEEP")
        self.assertIn("보호", decisions[0].reason)

    def test_low_score_stale_prunes(self) -> None:
        items = [_item("035420", "NAVER", 16)]
        scores = {"035420": 34}
        decisions = build_rule_hygiene_decisions(items, scores, set(), CFG, now=NOW)
        self.assertEqual(decisions[0].action, "PRUNE")
        self.assertIn("34점", decisions[0].reason)
        self.assertIn("16일", decisions[0].reason)

    def test_low_score_fresh_keeps(self) -> None:
        items = [_item("035420", "NAVER", 5)]
        scores = {"035420": 34}
        decisions = build_rule_hygiene_decisions(items, scores, set(), CFG, now=NOW)
        self.assertEqual(decisions[0].action, "KEEP")

    def test_max_names_overflow_prunes_lowest(self) -> None:
        # 상한 3 · 보호 1 · 점수 낮은 순으로 초과분 PRUNE
        cfg = {**CFG, "hygiene_max_names": 3, "hygiene_stale_days": 100}
        items = [
            _item("000001", "A", 1),
            _item("000002", "B", 2),
            _item("000003", "C", 3),
            _item("000004", "D", 4),
            _item("000005", "E", 5),
        ]
        scores = {
            "000001": 90,
            "000002": 80,
            "000003": 70,
            "000004": 20,
            "000005": 10,
        }
        protected = {"000001"}
        decisions = build_rule_hygiene_decisions(items, scores, protected, cfg, now=NOW)
        by = {d.code: d for d in decisions}
        self.assertEqual(by["000001"].action, "KEEP")
        # 5종목 → 상한 3 → 2개 PRUNE (최저점 000005, 000004)
        prunes = {d.code for d in decisions if d.action == "PRUNE"}
        self.assertEqual(prunes, {"000004", "000005"})

    def test_missing_settings_keys_fallback(self) -> None:
        bare: dict = {}  # 신규 키 전부 누락
        items = [_item("035420", "NAVER", 20)]
        scores = {"035420": 30}
        decisions = build_rule_hygiene_decisions(items, scores, set(), bare, now=NOW)
        self.assertEqual(decisions[0].action, "PRUNE")  # 기본 40점·14일


class RunHygieneFallbackTest(unittest.TestCase):
    def test_quota_error_rule_fallback(self) -> None:
        items = [_item("035420", "NAVER", 20)]
        cfg = {**CFG, "hygiene": "propose"}

        with mock.patch(
            "trading.watchlist_hygiene.manager.items", return_value=items
        ), mock.patch(
            "trading.watchlist_hygiene._protected_codes", return_value=set()
        ), mock.patch(
            "trading.watchlist_hygiene._load_score_map", return_value={"035420": 30}
        ), mock.patch(
            "utils.settings.get_watch_settings", return_value=cfg
        ), mock.patch(
            "trading.watchlist_hygiene._review_sync",
            return_value=AdvisorResult(skipped="Gemini quota exceeded"),
        ):
            result = run_hygiene("기본")
        self.assertEqual(result.model, "rule-fallback")
        self.assertFalse(result.skipped)
        self.assertEqual(len(result.prunes), 1)
        self.assertEqual(result.prunes[0].code, "035420")

    def test_ai_error_without_fallback_skips(self) -> None:
        items = [_item("035420", "NAVER", 20)]
        cfg = {**CFG, "hygiene_fallback_on_ai_error": False}

        with mock.patch(
            "trading.watchlist_hygiene.manager.items", return_value=items
        ), mock.patch(
            "trading.watchlist_hygiene._protected_codes", return_value=set()
        ), mock.patch(
            "trading.watchlist_hygiene._load_score_map", return_value={"035420": 30}
        ), mock.patch(
            "utils.settings.get_watch_settings", return_value=cfg
        ), mock.patch(
            "trading.watchlist_hygiene._review_sync",
            return_value=AdvisorResult(skipped="timeout"),
        ):
            result = run_hygiene("기본")
        self.assertEqual(result.skipped, "timeout")
        self.assertEqual(result.decisions, [])


class FormatHygieneTest(unittest.TestCase):
    def test_report_shape(self) -> None:
        from trading.watchlist_hygiene import HygieneResult

        result = HygieneResult(
            group="기본",
            model="rule-fallback",
            protected_count=2,
            total_items=5,
            max_names=40,
            decisions=[
                HygieneDecision("035420", "NAVER", "PRUNE", "점수 34점 / 16일 경과", 34, 16),
                HygieneDecision("005930", "삼성전자", "KEEP", "보유/대기 보호", 70, 3),
            ],
        )
        text = format_hygiene(result)
        self.assertIn("[1] 장후 워치리스트 정예화 점검", text)
        self.assertIn("rule-fallback", text)
        self.assertIn("전체 5종목 (상한 40종목)", text)
        self.assertIn("보호 제외: 2종목", text)
        self.assertIn("정리 제안(PRUNE): NAVER(035420)", text)
        self.assertIn("점수 34점 / 16일 경과", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


class ProtectedCodesTest(unittest.TestCase):
    def test_union(self) -> None:
        from trading.watchlist_hygiene import _protected_codes
        from types import SimpleNamespace

        portfolio = SimpleNamespace(positions={"005930": object(), "000660": object()})
        with mock.patch(
            "utils.settings.get_watch_settings",
            return_value={
                "hygiene_protect_held": True,
                "hygiene_protect_gap_queue": True,
            },
        ), mock.patch("utils.session.get_host_url", return_value="https://x"), mock.patch(
            "trading.portfolio_manager.get_portfolio", return_value=portfolio
        ), mock.patch(
            "trading.auto_stop.registered_codes", return_value={"035420"}
        ), mock.patch(
            "trading.gap_queue.list_items",
            return_value=[SimpleNamespace(code="247540")],
        ):
            codes = _protected_codes("https://x")
        self.assertEqual(codes, {"005930", "000660", "035420", "247540"})


if __name__ == "__main__":
    unittest.main()
