"""주포 판정 고도화 — 수급 순도(진성 기관) · 순매수일 VWAP 평단가 · 20일 모멘텀 · 주포 점수(-25~+22).
python -m unittest tests.test_smart_money"""

import unittest
from datetime import date, timedelta

from trading import smart_money_tracker as smt
from trading import smart_score as ss
from trading.kiwoom_tr_manager import FlowData, InvestorDay

BASE = date(2026, 10, 16)


def _day(i: int, close: int = 10000, *, foreign: int = 0, inst: int = 0, fin: int = 0,
         fq: int | None = None, iq: int | None = None, finq: int | None = None,
         volume: int = 100_000, vwap: float | None = None) -> InvestorDay:
    """i = 0 이 최신. 수량을 안 주면 금액(백만원) ÷ 종가로 환산. vwap 을 주면 거래대금 = vwap × 거래량."""
    to_qty = lambda amt: round(amt * 1_000_000 / close)  # noqa: E731
    value = round((vwap or close) * volume / 1_000_000)
    return InvestorDay(
        dt=f"{BASE - timedelta(days=i):%Y%m%d}", close=close, volume=volume, value=value,
        individual=0, foreign=foreign, institution=inst, pension=0, trust=0, private_fund=0, fin_invest=fin,
        foreign_qty=to_qty(foreign) if fq is None else fq,
        institution_qty=to_qty(inst) if iq is None else iq,
        fin_invest_qty=to_qty(fin) if finq is None else finq,
    )


class PurityTest(unittest.TestCase):
    def test_fin_invest_haircut_only_when_dominant(self) -> None:
        noisy = _day(0, inst=100, fin=80, iq=1000, finq=800)
        clean = _day(0, inst=100, fin=30, iq=1000, finq=300)
        # 기본 스무딩: 0.80 비율은 최대 감쇄 0.65, 0.30 비율은 시작 구간 직후 소폭 감쇄
        self.assertEqual((smt.amount(noisy, "institution"), smt.quantity(noisy, "institution")), (48, 480))
        self.assertEqual((smt.amount(clean, "institution"), smt.quantity(clean, "institution")), (98, 980))
        self.assertEqual(smt.amount(noisy, "foreign"), 0)

    def test_fin_invest_illusion_removed_from_leader(self) -> None:
        # 기관계 +100/일 이지만 그중 금융투자 +90 (차익·LP) → 진성 기관 +55/일 < 외국인 +70/일
        days = [_day(i, foreign=70, inst=100, fin=90) for i in range(60)]
        leader = smt.identify_main_entity(days)
        self.assertEqual(leader.key, "foreign")
        self.assertEqual(leader.other_name, smt.PURE_INSTITUTION_NAME)
        self.assertEqual(leader.other_amt, 42 * 60)

    def test_pure_institution_leader_named(self) -> None:
        days = [_day(i, foreign=10, inst=200, fin=120) for i in range(60)]
        leader = smt.identify_main_entity(days)
        self.assertEqual((leader.key, leader.name, leader.purified_days), ("institution", "기관(진성)", 60))
        self.assertEqual(leader.net_amt, 145 * 60)


class VwapTest(unittest.TestCase):
    def test_day_vwap(self) -> None:
        self.assertAlmostEqual(smt.day_vwap(_day(0, close=10000, vwap=10230)), 10230, delta=10)
        self.assertEqual(smt.day_vwap(_day(0, close=9000, volume=0)), 9000)

    def test_vwap_in_range_when_net_qty_near_zero(self) -> None:
        # 매수·매도가 대등해 순수량이 거의 0 → 예전 금액÷순수량은 가격대 밖으로 튐. 순매수일 VWAP 는 범위 안.
        days = []
        for i in range(60):
            close = 9000 + (i % 10) * 200
            amt = 500 if i % 2 == 0 else -499
            days.append(_day(i, close=close, foreign=amt, fq=50_000 if amt > 0 else -49_990))
        rows = days[:60]
        price, method = smt.estimate_avg_price(rows, "foreign")
        closes = [d.close for d in rows]
        self.assertEqual(method, smt.METHOD_VWAP)
        self.assertTrue(min(closes) <= price <= max(closes), price)
        naive = sum(d.foreign for d in rows) * 1_000_000 / sum(d.foreign_qty for d in rows)
        self.assertFalse(min(closes) <= naive <= max(closes))  # 예전 방식은 범위 밖

    def test_fallback_to_recent_20_day_vwap(self) -> None:
        recent = [_day(i, foreign=100) for i in range(20)]  # VWAP = 종가 10,000
        old = [_day(i, foreign=100, vwap=20000) for i in range(20, 60)]  # 거래대금 이상치 → VWAP 20,000
        price, method = smt.estimate_avg_price(recent + old, "foreign")
        self.assertEqual(method, smt.METHOD_VWAP_20)
        self.assertAlmostEqual(price, 10000, delta=1)

    def test_seller_resistance_is_sell_day_vwap(self) -> None:
        days = [_day(i, close=10000 + i * 10, foreign=-100, inst=-50) for i in range(60)]
        seller = smt.identify_main_entity(days)
        self.assertTrue(seller.is_seller)
        self.assertEqual(seller.method, smt.METHOD_SELL_VWAP)
        self.assertTrue(10000 <= seller.resistance <= 10590)

    def test_no_quantity_data(self) -> None:
        days = [_day(i, foreign=100, fq=0) for i in range(60)]
        self.assertEqual(smt.estimate_avg_price(days, "foreign"), (None, "수량 데이터 없음"))


class MomentumTest(unittest.TestCase):
    def test_transition_when_recent_20_days_sell_strongly(self) -> None:
        days = [_day(i, foreign=-70) for i in range(20)] + [_day(i, foreign=100) for i in range(20, 60)]
        leader = smt.identify_main_entity(days)
        self.assertEqual((leader.net_amt, leader.recent_net_amt), (2600, -1400))
        self.assertTrue(leader.transition)

    def test_no_transition_when_mild(self) -> None:
        days = [_day(i, foreign=-20) for i in range(20)] + [_day(i, foreign=100) for i in range(20, 60)]
        self.assertFalse(smt.identify_main_entity(days).transition)


class LeaderScoreTest(unittest.TestCase):
    @staticmethod
    def _score(current: int, days: list[InvestorDay]):
        prices = [(d.dt, d.close) for d in days]
        prices[0] = (prices[0][0], current)
        data = FlowData("000001", "테스트", prices=prices, investor=days)
        ctx = ss._context(data)
        section, factors = ss._section_leader(data, ctx, smt.identify_main_entity(days))
        return section, sum(f.points for f in factors)

    def test_touch_plus_10_and_summary(self) -> None:
        section, pts = self._score(10050, [_day(i, foreign=100) for i in range(60)])  # 평단 10,000 대비 +0.5%
        self.assertEqual(pts, 10)
        self.assertIn("(주포점수: +10점/지지선 터치) [VWAP 보정완료]", section.summary)

    def test_break_minus_15(self) -> None:
        _, pts = self._score(9600, [_day(i, foreign=100) for i in range(60)])
        self.assertEqual(pts, -15)

    def test_transition_caps_support_bonus(self) -> None:
        days = [_day(i, foreign=-70) for i in range(20)] + [_day(i, foreign=100) for i in range(20, 60)]
        section, pts = self._score(10050, days)
        self.assertEqual(pts, 5)  # 터치 +10 × 0.5
        self.assertIn("이탈·교체", section.summary)

    def test_seller_pressure_floor_minus_25(self) -> None:
        _, pts = self._score(10000, [_day(i, foreign=-1000, inst=-1000) for i in range(60)])
        self.assertEqual(pts, -25)

    def test_constants_are_original_scale(self) -> None:
        self.assertEqual(
            (ss._PTS_PULLBACK, ss._PTS_ABOVE, ss._PTS_TOUCH, ss._PTS_BREAK, ss._PTS_REBOUND, ss._PTS_EXODUS, ss._PTS_SELL_MAX),
            (15, 8, 10, -15, 6, -10, -25),
        )


class BreakdownTest(unittest.TestCase):
    def test_all_items_grouped_label_first(self) -> None:
        import re

        F = ss.Factor
        factors = [F("leader", 8, "지지선 위 안착"), F("leader", 6, "반등 신호"), F("short", 20, "공매도 평단 돌파"),
                   F("smart", 12, "양매수"), F("detail", -2, "연기금 순매도"), F("program", 4, "최근일 순매수"),
                   F("program", -3, "20일 순매도")]
        sections = [ss.Section(k, [], "", available=k != "credit") for k, _, _ in ss.CATEGORIES]
        score = ss.SmartScore(total=75, conclusion="매수 긍정적", sections=sections, factors=factors)
        html = "\n".join(ss.score_breakdown_lines(score))
        self.assertIn("<blockquote expandable>- 지지선 위 안착 → +8 | 반등 신호 → +6</blockquote>", html)
        self.assertEqual(html.count("<blockquote expandable>"), 5)  # 가감이 있는 영역마다 하나씩
        text = re.sub(r"<[^>]+>", "", html).replace("&gt;", ">")
        lines = text.splitlines()
        self.assertEqual(lines[0], "[점수 구성] 기본 30 + 가점 50 − 감점 5 = 75점")
        heads = [line for line in lines if line.startswith("* ")]
        self.assertEqual([h.split(" [")[0] for h in heads], ["* 공매도", "* 주포 포지션", "* 외인·기관", "* 프로그램", "* 수급 주체"])
        self.assertIn("* 프로그램 [+] +1점 (가점)", lines)
        self.assertIn("- 최근일 순매수 → +4 | 20일 순매도 → -3", lines)
        self.assertIn("> 가감 없음(0점): 개인 매물대 · 외국인 지분 · 대차잔고", lines)
        self.assertIn("> 데이터 없음(중립 0점): 신용잔고", lines)

    def test_formula_unbounded(self) -> None:
        score = ss.SmartScore(total=110, conclusion="", sections=[], factors=[ss.Factor("short", 80, "x")])
        self.assertEqual(ss.score_formula(score), "기본 30 + 가점 80 − 감점 0 = 110점")


class UnboundedScoreTest(unittest.TestCase):
    def test_smart_score_above_100_and_below_0(self) -> None:
        from unittest import mock

        data = FlowData("000001", "테스트", prices=[("20261016", 10000)])
        big = [ss.Factor("short", 60, "a"), ss.Factor("smart", 40, "b")]
        with mock.patch.object(ss, "_section_leader", return_value=(ss.Section("leader", [], ""), big)):
            self.assertEqual(ss.calculate_smart_score(data).total, 30 + 100)
        low = [ss.Factor("short", -50, "a")]
        with mock.patch.object(ss, "_section_leader", return_value=(ss.Section("leader", [], ""), low)):
            self.assertEqual(ss.calculate_smart_score(data).total, 30 - 50)

    def test_total_score_unbounded(self) -> None:
        from trading.total_score import calculate_total_score

        high = calculate_total_score(130, 130, sector_100=100, market_100=100, liquidity=100, event_catalyst=100, extras=10)
        self.assertGreater(high.total, 100)
        low = calculate_total_score(-20, -20, sector_100=0, market_100=0, liquidity=0, event_catalyst=0, extras=-10)
        self.assertLess(low.total, 0)
        capped = calculate_total_score(130, 130, sector_100=100, market_100=100, panic=True)
        self.assertEqual(capped.total, 50)  # Panic 상한은 규칙이라 유지


if __name__ == "__main__":
    unittest.main()
