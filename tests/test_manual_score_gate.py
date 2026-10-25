"""수동 매수 종합 점수 게이트 — auto buy 와 같은 recmtotal 종합 점수 기준을 텔레그램 buy 에도 적용.
python -m unittest tests.test_manual_score_gate"""

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from trading import entry_guard as eg


def _item(total: int, supply: int = 70, chart: int = 45, aux: int = 55):
    br = SimpleNamespace(total=total, supply_100=supply, chart_100=chart, aux_100=aux, sector_100=50, market_100=50,
                         liquidity_100=50, event_100=50)
    return SimpleNamespace(total=total, score_breakdown=lambda: br, chart=SimpleNamespace(code="005930", name="삼성전자"))


class ScoreStockTest(unittest.TestCase):
    def test_returns_item_or_reason(self) -> None:
        from trading import recm_total as rt

        chart = SimpleNamespace(scored=True, name="삼성전자", excluded="", error="")
        flow = SimpleNamespace(has_any=True, label="삼성전자(005930)")
        with (
            mock.patch.object(rt, "evaluate_stock", return_value=chart) as ev,
            mock.patch.object(rt, "fetch_flow_data", return_value=flow),
            mock.patch.object(rt, "calculate_smart_score", return_value="sd"),
        ):
            item = rt.score_stock("host", "005930", "삼성전자", regimes={})
        self.assertIsInstance(item, rt.TotalItem)
        self.assertTrue(ev.call_args.kwargs["with_liquidity"])
        with mock.patch.object(rt, "evaluate_stock", return_value=SimpleNamespace(scored=False, excluded="관리종목", error="")):
            self.assertEqual(rt.score_stock("host", "005930", regimes={}), "관리종목")
        with (
            mock.patch.object(rt, "evaluate_stock", return_value=chart),
            mock.patch.object(rt, "fetch_flow_data", return_value=SimpleNamespace(has_any=False, label="x")),
        ):
            self.assertEqual(rt.score_stock("host", "005930", regimes={}), "수급 데이터 없음")


class CheckTotalScoreTest(unittest.TestCase):
    def test_pass_fail_unknown(self) -> None:
        ok = eg.check_total_score(_item(62), 60)
        self.assertTrue(ok.ok)
        self.assertEqual(ok.label, "종합 점수")
        self.assertIn("62점 (수급 70 · 차트 45 · 환경·재료 55) · 기준 60점 (auto buy 와 동일)", ok.detail)
        low = eg.check_total_score(_item(48), 60)
        self.assertFalse(low.ok)
        self.assertIn("12점 미달", low.detail)
        unknown = eg.check_total_score("수급 데이터 없음", 60)
        self.assertIsNone(unknown.ok)
        self.assertFalse(unknown.hard)
        self.assertIn("수급 데이터 없음", unknown.detail)


class CheckEntryWiringTest(unittest.TestCase):
    def _run(self, source: str, cfg: dict | None = None, score=None):
        base = {"enabled": True, "manual_score_check": True}
        patches = [
            mock.patch.object(eg, "get_entry_guard", return_value={**base, **(cfg or {})}),
            mock.patch("utils.stock_lookup.lookup_stock_meta", return_value={"market": "0"}),
            mock.patch("trading.stock_recommender.load_daily_frame", return_value=None),
            mock.patch("api.ka10080.fetch_today_minutes", return_value=None),
            mock.patch("api.ka10003.fetch_trade_strength", return_value=None),
            mock.patch("api.ka10004.fetch_order_book", return_value=None),
            mock.patch.object(eg, "entries_today", return_value=[]),
            mock.patch("trading.recm_total.score_stock", return_value=score if score is not None else _item(48)),
            mock.patch("utils.settings.get_auto_buy_settings", return_value={"min_score": 60}),
        ]
        for p in patches:
            p.start()
        try:
            return eg.check_entry("host", "005930", 70000, 1, source=source, name="삼성전자", markets={},
                                  now=datetime(2026, 10, 26, 11, 0))
        finally:
            for p in reversed(patches):
                p.stop()

    def test_manual_includes_score_and_fails_below_cutoff(self) -> None:
        result = self._run(eg.SOURCE_MANUAL)
        score = next(c for c in result.checks if c.key == "score")
        self.assertFalse(score.ok)
        self.assertEqual(result.checks[0].key, "score")
        self.assertIs(eg.recent_score("005930").total, 48)

    def test_auto_and_disabled_skip_score(self) -> None:
        self.assertNotIn("score", [c.key for c in self._run(eg.SOURCE_AUTO).checks])
        off = self._run(eg.SOURCE_MANUAL, {"manual_score_check": False})
        self.assertNotIn("score", [c.key for c in off.checks])


class RecentScoreTest(unittest.TestCase):
    def test_cache_ttl(self) -> None:
        eg.remember_score("000660", _item(71), now=100.0)
        self.assertEqual(eg.recent_score("000660", now=100.0 + eg.SCORE_CACHE_SEC - 1).total, 71)
        self.assertIsNone(eg.recent_score("000660", now=100.0 + eg.SCORE_CACHE_SEC + 1))
        self.assertIsNone(eg.recent_score("999999"))


class ManualJournalTest(unittest.TestCase):
    def test_reason_and_scores_from_recent_score(self) -> None:
        from telegram.commands import buy

        with mock.patch.object(eg, "recent_score", return_value=_item(48)):
            reason, scores = buy._manual_journal("005930", 10, 70000)
        self.assertEqual(reason, "수동 매수 · 종합 48점 · 지정가 70,000원 · 10주 (텔레그램 buy)")
        self.assertEqual(scores["종합"], 48)
        with mock.patch.object(eg, "recent_score", return_value=None):
            reason, scores = buy._manual_journal("005930", 3, None)
        self.assertEqual((reason, scores), ("수동 매수 · 시장가 · 3주 (텔레그램 buy)", {}))


if __name__ == "__main__":
    unittest.main()
