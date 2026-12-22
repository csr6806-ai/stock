"""장후 익일 추천 다중 조건식·연속 가점·유동성·이벤트·스냅샷.
python -m unittest tests.test_nextday_pick_ranking
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading.kiwoom_tr_manager import FlowData
from trading.nextday_pick import (
    _compute_rank_score,
    _filter_liquidity,
    _match_stock_events,
    _rank_key,
    run_pick,
)
from trading.smart_score import Factor, SmartScore

_CFG = {
    "use_composite_rank_key": True,
    "leader_bonus_per_pt": 1.0,
    "leader_bonus_cap": 8.0,
    "min_avg_value_krw": 0,
    "stock_event_warn_penalty": 0,
    "pick_history_log_enabled": True,
}


def _score(total: int, leader: int = 0) -> SmartScore:
    factors = [Factor("leader", leader, "주포")] if leader else []
    return SmartScore(total=total, conclusion=f"{total}점", sections=[], factors=factors)


def _flow(code: str, name: str = "", avg_value=None) -> FlowData:
    data = FlowData(stk_cd=code, stk_nm=name or code)
    data.investor = [SimpleNamespace()]
    data.prices = [("20261218", 10000)]
    if avg_value is not None:
        data.avg_value = avg_value
    return data


class RankKeyTest(unittest.TestCase):
    def test_composite_prefers_high_total(self) -> None:
        high = (_flow("A"), _score(92, 0))
        low = (_flow("B"), _score(62, 1))
        self.assertGreater(_rank_key(high, cfg=_CFG), _rank_key(low, cfg=_CFG))
        legacy = dict(_CFG, use_composite_rank_key=False)
        self.assertLess(_rank_key(high, cfg=legacy), _rank_key(low, cfg=legacy))

    def test_leader_bonus_cap(self) -> None:
        score = _score(70, 20)
        self.assertEqual(_compute_rank_score(score, _CFG), 78.0)


class FilterAndEventTest(unittest.TestCase):
    def test_liquidity_floor_and_fail_open(self) -> None:
        ranked = [
            (_flow("LOW", avg_value=1_000_000_000), _score(80)),
            (_flow("UNK"), _score(70)),
            (_flow("OK", avg_value=4_000_000_000), _score(60)),
        ]
        kept, excluded = _filter_liquidity(ranked, {"min_avg_value_krw": 3_000_000_000})
        self.assertEqual([d.stk_cd for d, _ in kept], ["UNK", "OK"])
        self.assertEqual(excluded, [("LOW", "LOW")])

    def test_stock_event_mapping_and_penalty(self) -> None:
        ranked = [(_flow("005930", "삼성"), _score(80))]
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        events = [
            {
                "code": "005930",
                "title": "실적발표",
                "date": tomorrow,
                "impact": "HIGH",
                "event_type": "EARNINGS",
                "status": "UPCOMING",
            }
        ]
        flags = _match_stock_events(ranked, events, dates={date.today() + timedelta(days=1)})
        self.assertIn("005930", flags)
        penalized = _compute_rank_score(_score(80), _CFG, event_penalty=5)
        self.assertEqual(penalized, 75.0)


class RunPickRankingTest(unittest.TestCase):
    def _patches(self, hits):
        calls = {"flow": []}

        def fake_flow(host, code, name=""):
            calls["flow"].append(code)
            return _flow(code, name)

        scores = {code: _score(80 - i) for i, (code, _name, _seqs) in enumerate(hits)}

        by_seq: dict[str, list[tuple[str, str]]] = {}
        for code, name, seqs in hits:
            for seq in seqs:
                by_seq.setdefault(str(seq), []).append((code, name))

        def fake_stocks(seq):
            return list(by_seq.get(str(seq), []))

        return calls, mock.patch.multiple(
            "trading.nextday_pick",
            fetch_condition_stocks=fake_stocks,
            fetch_condition_hits=mock.Mock(return_value=hits),
            fetch_flow_data=fake_flow,
            calculate_smart_score=lambda data: scores[data.stk_cd],
            _portfolio_snapshot=mock.Mock(return_value=(set(), {}, {}, None)),
            _swap_lines_for_pick=mock.Mock(return_value=[]),
            _nextday_cfg=mock.Mock(return_value=dict(_CFG)),
            _pick_filter_cfg=mock.Mock(
                return_value={
                    "exclude_held_in_pick": False,
                    "respect_sector_cap": False,
                    "event_calendar_enabled": False,
                    "event_high_impact_top_n_cap": 2,
                    "bear_regime_score_bonus": 10,
                    "bear_regime_top_n_cap": 2,
                }
            ),
        )

    def test_multi_cond_dedup_analyzes_once(self) -> None:
        hits = [("005930", "삼성", ["0", "1"]), ("000660", "하이닉스", ["2"])]
        calls, patcher = self._patches(hits)
        with patcher, mock.patch("trading.market_analyzer.get_market_status", return_value={}):
            with mock.patch("trading.nextday_pick._append_pick_history_jsonl"):
                result = run_pick("host", "0,1,2,3,4")
        self.assertEqual(result.cond_hits_unique, 2)
        self.assertEqual(calls["flow"], ["005930", "000660"])

    def test_history_write_and_fail_safe(self) -> None:
        hits = [("005930", "삼성", ["0"])]
        calls, patcher = self._patches(hits)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pick_history.jsonl"
            with patcher, mock.patch("trading.market_analyzer.get_market_status", return_value={}):
                with mock.patch("trading.nextday_pick._HISTORY_PATH", path):
                    with mock.patch(
                        "trading.nextday_pick.fetch_condition_stocks",
                        return_value=[("005930", "삼성")],
                    ):
                        result = run_pick("host", "0", top_n=1)
            self.assertEqual(result.ranked[0][0].stk_cd, "005930")
            lines = path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            row = json.loads(lines[0])
            self.assertEqual(row["picks"][0]["code"], "005930")

        calls, patcher = self._patches(hits)
        with patcher, mock.patch("trading.market_analyzer.get_market_status", return_value={}):
            with mock.patch(
                "trading.nextday_pick.fetch_condition_stocks",
                return_value=[("005930", "삼성")],
            ):
                with mock.patch(
                    "trading.nextday_pick._HISTORY_PATH",
                    Path("/proc/nextday-pick-readonly/pick_history.jsonl"),
                ):
                    result = run_pick("host", "0")
        self.assertTrue(result.ranked)


if __name__ == "__main__":
    unittest.main()
