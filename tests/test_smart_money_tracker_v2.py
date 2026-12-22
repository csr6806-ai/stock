"""주포 수급 스무딩·시간감쇠·쌍끌이/손바뀜.  python -m unittest tests.test_smart_money_tracker_v2"""

from __future__ import annotations

import re
import unittest
from datetime import date, timedelta
from unittest import mock

from trading import smart_money_tracker as smt
from trading import smart_score as ss
from trading.kiwoom_tr_manager import FlowData, InvestorDay

BASE = date(2026, 12, 22)
_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF]")


def _day(i: int, close: int = 10000, *, foreign: int = 0, inst: int = 0, fin: int = 0,
         individual: int = 0, volume: int = 100_000, vwap: float | None = None) -> InvestorDay:
    to_qty = lambda amt: round(amt * 1_000_000 / close)  # noqa: E731
    value = 0 if vwap == 0 else round((vwap or close) * volume / 1_000_000)
    vol = 0 if vwap == 0 else volume
    return InvestorDay(
        dt=f"{BASE - timedelta(days=i):%Y%m%d}", close=close, volume=vol, value=value,
        individual=individual, foreign=foreign, institution=inst, pension=0, trust=0, private_fund=0,
        fin_invest=fin, foreign_qty=to_qty(foreign), institution_qty=to_qty(inst), fin_invest_qty=to_qty(fin),
    )


class HaircutTest(unittest.TestCase):
    def test_smooth_bounds_and_legacy(self) -> None:
        low = _day(0, inst=100, fin=20)
        mid = _day(0, inst=100, fin=50)
        high = _day(0, inst=100, fin=80)
        self.assertEqual(smt._fin_noise_haircut_ratio(low), 0.0)
        self.assertAlmostEqual(smt._fin_noise_haircut_ratio(mid), 0.65 * (0.50 - 0.25) / 0.50)
        self.assertAlmostEqual(smt._fin_noise_haircut_ratio(high), 0.65)
        with mock.patch.object(smt, "_load_cfg", return_value={**smt._CFG_DEFAULTS, "smooth_fin_noise": False}):
            self.assertEqual(smt._fin_noise_haircut_ratio(mid), 0.5)
            below = _day(0, inst=100, fin=40)
            self.assertEqual(smt._fin_noise_haircut_ratio(below), 0.0)


class DecayAndTransitionTest(unittest.TestCase):
    def test_decay_avg_above_flat_avg_when_recent_buys_are_higher(self) -> None:
        recent = [_day(i, close=12000, foreign=100, vwap=12000) for i in range(20)]
        old = [_day(i, close=10000, foreign=100, vwap=10000) for i in range(20, 60)]
        leader = smt.identify_main_entity(recent + old)
        self.assertIsNotNone(leader.avg_price)
        self.assertIsNotNone(leader.decay_avg_price)
        self.assertGreater(leader.decay_avg_price, leader.avg_price)

    def test_decay_none_when_outside_band(self) -> None:
        rows = [_day(i, close=10000, foreign=100, vwap=50000) for i in range(60)]
        self.assertIsNone(smt._decay_avg_price(rows, "foreign", buy=True))

    def test_transition_severity_bands(self) -> None:
        def leader_for(recent_sell: int):
            days = [_day(i, foreign=-recent_sell) for i in range(20)] + [_day(i, foreign=100) for i in range(20, 60)]
            return smt.identify_main_entity(days)

        none = leader_for(10)  # 200 / (4000-200)=0.052
        watch = leader_for(40)  # 800 / (4000-800)=0.25
        confirmed = leader_for(70)
        self.assertEqual(none.transition_severity, "none")
        self.assertFalse(none.transition)
        self.assertEqual(watch.transition_severity, "watch")
        self.assertFalse(watch.transition)
        self.assertEqual(confirmed.transition_severity, "confirmed")
        self.assertTrue(confirmed.transition)


class DualHandoffRetailTest(unittest.TestCase):
    def test_dual_buy_ratio(self) -> None:
        strong = [_day(i, foreign=100, inst=50) for i in range(60)]
        weak = [_day(i, foreign=100, inst=20) for i in range(60)]
        self.assertTrue(smt.identify_main_entity(strong).dual_buy)
        self.assertFalse(smt.identify_main_entity(weak).dual_buy)

    def test_handoff_foreign_sell_institution_absorb(self) -> None:
        days = [_day(i, foreign=-80, inst=60) for i in range(20)] + [
            _day(i, foreign=120, inst=10) for i in range(20, 60)
        ]
        leader = smt.identify_main_entity(days)
        self.assertEqual(leader.key, "foreign")
        self.assertTrue(leader.handoff)
        self.assertIn("기관", leader.handoff_to)

    def test_retail_uses_vwap_then_close_fallback(self) -> None:
        vwap_days = [_day(i, close=10000, individual=100, vwap=11000) for i in range(20)]
        retail = smt.estimate_retail_cost(vwap_days)
        self.assertIsNotNone(retail)
        self.assertAlmostEqual(retail.avg_price, 11000, delta=20)
        close_days = [_day(i, close=10000, individual=100, vwap=0) for i in range(20)]
        fallback = smt.estimate_retail_cost(close_days)
        self.assertIsNotNone(fallback)
        self.assertAlmostEqual(fallback.avg_price, 10000, delta=1)


class ScoreCompatTest(unittest.TestCase):
    def _points(self, days):
        prices = [(d.dt, d.close) for d in days]
        prices[0] = (prices[0][0], 10050)
        data = FlowData("000001", "테스트", prices=prices, investor=days)
        ctx = ss._context(data)
        section, factors = ss._section_leader(data, ctx, smt.identify_main_entity(days))
        return section, sum(f.points for f in factors)

    def test_score_adjust_off_keeps_points_and_on_adds_small_bonus(self) -> None:
        days = [_day(i, foreign=100, inst=50) for i in range(60)]
        section, pts = self._points(days)
        self.assertEqual(pts, 10)
        text = "\n".join(section.lines)
        self.assertIn("쌍끌이", text)
        self.assertIsNone(_EMOJI.search(text))
        with mock.patch("trading.smart_money_tracker._load_cfg", return_value={**smt._CFG_DEFAULTS, "score_adjust_enabled": True}):
            _, boosted = self._points(days)
        self.assertEqual(boosted, 12)


if __name__ == "__main__":
    unittest.main()
