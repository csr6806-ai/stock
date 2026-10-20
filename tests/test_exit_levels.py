"""최후 손절 하한(-8%) · 최종 익절(+20%) — auto_stop 계획·기존 감시 갱신 · auto sell 판정.  python -m unittest tests.test_exit_levels"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading import auto_stop, exit_policy
from trading.recm_sell_scoring import SellOpportunity
from utils.settings import get_exit_policy


class ExitPlanTest(unittest.TestCase):
    def test_defaults_are_8_and_20(self) -> None:
        self.assertEqual(exit_policy.final_levels_pct(), (8.0, 20.0))

    def test_plan_floor_and_final_take(self) -> None:
        plan = exit_policy.build_plan(10000, 2.0, plan_target=11000)
        self.assertEqual(plan.stop, 9700)  # ATR 동적 손절 3% 유지
        self.assertEqual(plan.tp1, 10300)  # 1차 익절 유지
        self.assertEqual(plan.hard_floor, 9200)  # -8%
        self.assertEqual(plan.tp2, 12000)  # +20% (추천 목표가 대신)

    def test_final_take_off_keeps_old_tp2(self) -> None:
        cfg = {**get_exit_policy(), "final_take_pct": 0}
        plan = exit_policy.build_plan(10000, 2.0, plan_target=11000, cfg=cfg)
        self.assertEqual(plan.tp2, 11000)


class RefreshExistingTest(unittest.TestCase):
    def test_existing_entries_get_new_levels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(auto_stop, "_FILE", Path(tmp) / "stops.json"):
            fresh = auto_stop.StopEntry("000001", "A", 10, 9700, 10000, "-", "", hard_floor=9300, tp1=10300, tp2=10900)
            done = auto_stop.StopEntry("000002", "B", 5, 10050, 10000, "-", "", hard_floor=9300, tp1=10300, tp2=10900, stage=2)
            rebased = auto_stop.StopEntry("000003", "C", 5, 8550, 10000, "-", "", hard_floor=8370, tp1=10300, tp2=10900)
            auto_stop._save({e.stk_cd: e for e in (fresh, done, rebased)})
            self.assertEqual(auto_stop.refresh_final_levels(get_exit_policy()), 3)
            got = {e.stk_cd: e for e in auto_stop.list_stops()}
            self.assertEqual(auto_stop.refresh_final_levels(get_exit_policy()), 0)  # 두 번째는 변화 없음
        self.assertEqual((got["000001"].hard_floor, got["000001"].tp2, got["000001"].stop_price), (9200, 12000, 9700))
        self.assertEqual((got["000002"].hard_floor, got["000002"].tp2), (9200, 10900))  # 2차 익절 끝난 종목은 tp2 유지
        self.assertEqual(got["000003"].hard_floor, 8370)  # 손절가 아래로 다시 잡은 하한은 더 조이지 않음
        self.assertEqual(got["000003"].tp2, 12000)


class AutoSellLevelsTest(unittest.TestCase):
    @staticmethod
    def opp(price: int) -> SellOpportunity:
        return SellOpportunity("000001", "A", price=price, avg_price=10000)

    def test_floor_stop_full_regardless_of_risk(self) -> None:
        o = self.opp(9150)  # -8.5%, 위험 점수 0
        self.assertTrue(o.floor_stop and o.hard_stop and o.strong)
        self.assertEqual((o.verdict, o.sell_thirds), ("매도 강력 권장", 3))
        self.assertIn("최후 손절선", o.trigger_text)

    def test_minus_6_without_risk_is_not_stop(self) -> None:
        o = self.opp(9400)
        self.assertFalse(o.hard_stop)
        self.assertEqual(o.verdict, "안정 보유")

    def test_final_take_full(self) -> None:
        o = self.opp(12100)  # +21%
        self.assertTrue(o.hard_take and o.strong)
        self.assertEqual((o.verdict, o.sell_thirds), ("매도 강력 권장", 3))
        self.assertIn("최종 익절 +20%", o.sell_type)
        self.assertFalse(self.opp(11900).hard_take)


if __name__ == "__main__":
    unittest.main()
