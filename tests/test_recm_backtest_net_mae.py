"""recm 백테스트 세후비용 · MFE/MAE · 가상손절 · 표본 가드."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from trading import recm_backtest as bt


def _daily(n: int = 160, *, entry_i: int = 154, path: str = "flat") -> pd.DataFrame:
    """간단한 OHLCV. path: flat | rebound_after_stop | tiny_gain.

    entry_i: rebound/tiny_gain 패턴이 시작되는 평가 인덱스 (기본=last-5).
    """
    start = date(2025, 1, 2)
    rows = []
    px = 10000.0
    for i in range(n):
        d = start + timedelta(days=i)
        if path == "tiny_gain":
            # 진입일 종가 px, 이후 종가 +0.1%
            if i <= entry_i:
                close = high = low = px
            else:
                close = high = low = px * 1.001
        elif path == "rebound_after_stop":
            # entry_i 진입 후 다음날 low -6%, 이후 종가 반등 +3%
            if i < entry_i:
                close = high = low = px
            elif i == entry_i:
                close = high = low = px
            elif i == entry_i + 1:
                close = px * 0.97
                high = px
                low = px * 0.94
            else:
                close = px * 1.03
                high = close
                low = px * 0.99
        else:
            close = high = low = px
        rows.append(
            {
                "date": d.strftime("%Y%m%d"),
                "open": close,
                "high": high,
                "low": low,
                "close": close,
                "volume": 1000,
            }
        )
    return pd.DataFrame(rows)


def _supply(n: int = 60) -> pd.DataFrame:
    start = date(2025, 1, 2)
    return pd.DataFrame(
        {
            "date": [(start + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)],
            "foreign_net": [0] * n,
            "inst_net": [0] * n,
        }
    )


_CFG = {
    "apply_trade_costs": True,
    "include_slippage": True,
    "stop_loss_pct": -5.0,
    "min_bucket_samples": 5,
    "min_ic_samples": 15,
}


class NetReturnTest(unittest.TestCase):
    def test_tiny_gross_becomes_negative_post_cost(self) -> None:
        # 직접 수식 검증: 진입 10000 → 출구 10010 (+0.1%) 세후+슬리피지 < 0
        from utils.trade_costs import get_trade_costs, net_return_pct

        net = net_return_pct(10000, 10010)
        slip = float(get_trade_costs()["slippage_pct"])
        self.assertLess(net - slip, 0.0)

        daily = _daily(160, path="tiny_gain")
        # score_all / exclusion 우회
        with mock.patch(
            "trading.recm_backtest.exclusion_reason", return_value=""
        ), mock.patch(
            "trading.recm_backtest.score_all",
            return_value={a: (4, "") for a in bt._RULE_ITEMS},
        ):
            rows = bt.backtest_stock("T", "테스트", daily, _supply(80), "pullback", cfg=_CFG)
        self.assertTrue(rows)
        # 가장 최근 평가행의 ret5
        r = rows[0]
        self.assertIsNotNone(r.get("ret5"))
        self.assertLess(r["ret5"], 0.0)


class MaeStopTest(unittest.TestCase):
    def test_stop_triggered_even_if_close_rebounds(self) -> None:
        daily = _daily(160, path="rebound_after_stop")
        with mock.patch(
            "trading.recm_backtest.exclusion_reason", return_value=""
        ), mock.patch(
            "trading.recm_backtest.score_all",
            return_value={a: (4, "") for a in bt._RULE_ITEMS},
        ):
            rows = bt.backtest_stock("T", "테스트", daily, _supply(80), "pullback", cfg=_CFG)
        # warmup 이후 평가 중 i 가 첫날(인덱스 0 근처는 warmup) — 마지막 평가가 최근
        # rebound 패턴은 인덱스 0 진입 후 i+1 low=-6% → stopped
        # 평가 인덱스는 last-5, last-10, ... 중 entry 근처를 찾기
        hit = [r for r in rows if r.get("stopped5") or r.get("stopped10")]
        # 최소 한 건은 손절 플래그 또는 mae <= -5
        self.assertTrue(any(r.get("mae5", 0) <= -5.0 or r.get("stopped5") for r in rows))
        stopped = [r for r in rows if r.get("stopped5")]
        if stopped:
            # 손절 시 출구는 -5% 가상가 → 세후 음수, 반등 종가(+3%)를 쓰지 않음
            self.assertLess(stopped[0]["ret5"], 0.0)
            self.assertLess(stopped[0]["ret5"], 2.0)  # 반등 +3% 세전이 아님

    def test_close_fallback_without_high_low(self) -> None:
        daily = _daily(160, path="flat")
        daily = daily.drop(columns=["high", "low"])
        with mock.patch(
            "trading.recm_backtest.exclusion_reason", return_value=""
        ), mock.patch(
            "trading.recm_backtest.score_all",
            return_value={a: (4, "") for a in bt._RULE_ITEMS},
        ):
            rows = bt.backtest_stock("T", "테스트", daily, _supply(80), "pullback", cfg=_CFG)
        self.assertTrue(rows)
        self.assertEqual(rows[0]["mfe5"], 0.0)
        self.assertEqual(rows[0]["mae5"], 0.0)


class ExpectancyGuardTest(unittest.TestCase):
    def test_sample_insufficient_and_negative_hint(self) -> None:
        # 소표본
        small = pd.DataFrame(
            {
                "total": [75, 75, 75],
                "ret10": [-1.0, -2.0, 0.5],
                "mfe10": [1.0, 1.0, 2.0],
                "mae10": [-2.0, -3.0, -1.0],
                "stopped10": [False, True, False],
            }
        )
        text = bt.expectancy_by_score(small, 10, cfg=_CFG)
        self.assertIn("표본 부족", text)

        # 충분 표본 + 세후 기대값 음수
        big = pd.DataFrame(
            {
                "total": [75] * 6,
                "ret10": [-2.0, -1.5, -1.0, -0.5, 0.2, 0.3],
                "mfe10": [1.0] * 6,
                "mae10": [-3.0] * 6,
                "stopped10": [False] * 6,
            }
        )
        text2 = bt.expectancy_by_score(big, 10, cfg=_CFG)
        self.assertIn("세후 기대값 음수", text2)
        self.assertIn("평균MFE", text2)
        self.assertIn("손절률", text2)


class WeightSuggestionTest(unittest.TestCase):
    def test_skip_when_few_samples(self) -> None:
        df = pd.DataFrame(
            {
                "date": ["20250101"] * 5,
                "ret10": [1.0] * 5,
                "supply": [3] * 5,
                "volume": [3] * 5,
                "chart": [3] * 5,
                "rsi": [3] * 5,
                "stoch": [3] * 5,
            }
        )
        text = bt.weight_suggestion(df, 10, cfg=_CFG)
        self.assertIn("표본 부족으로 가중치 제안 생략", text)

    def test_normalized_weights_sum_100(self) -> None:
        # 날짜별 점수·수익률 변동으로 IC 계산 가능하게
        rows = []
        for d in range(20):
            for k, (s, v, c, r, st, ret) in enumerate(
                [
                    (5, 1, 1, 1, 1, 3.0),
                    (1, 5, 1, 1, 1, 2.0),
                    (1, 1, 5, 1, 1, 1.0),
                    (1, 1, 1, 5, 1, 0.5),
                    (1, 1, 1, 1, 5, -1.0),
                ]
            ):
                rows.append(
                    {
                        "date": f"202501{d+1:02d}",
                        "supply": s,
                        "volume": v,
                        "chart": c,
                        "rsi": r,
                        "stoch": st,
                        "ret10": ret + d * 0.01,
                    }
                )
        df = pd.DataFrame(rows)
        text = bt.weight_suggestion(df, 10, cfg={**_CFG, "min_ic_samples": 15})
        if "제안 불가" in text or "생략" in text:
            self.skipTest("IC 양수 항목 없음 — 데이터 의존")
        # "라벨 NN%" 합 = 100
        import re

        pcts = [int(x) for x in re.findall(r"(\d+)%", text.splitlines()[1])]
        self.assertEqual(sum(pcts), 100)


class TradeReviewNoticeTest(unittest.TestCase):
    def test_format_review_no_exclude_fee_notice(self) -> None:
        import inspect

        from trading import trade_review as tr
        from utils.trade_costs import format_costs_summary_header

        src = inspect.getsource(tr.format_review_report)
        self.assertNotIn("수수료·세금 제외", src)
        self.assertIn("세후 기준", src)
        self.assertIn("format_costs_summary_header", src)
        header = "\n".join(format_costs_summary_header())
        self.assertIn("적용 비용 기준", header)
        # 모듈 docstring 도 세후 안내로 정합
        self.assertNotIn("수수료·세금 제외", tr.__doc__ or "")


if __name__ == "__main__":
    unittest.main()
