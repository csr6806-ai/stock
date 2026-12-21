"""추천 백테스트 휩쏘·MFE 포획·손절폭 민감도.
python -m unittest tests.test_recm_backtest_diagnostics
"""

from __future__ import annotations

import re
import unittest
from datetime import date, timedelta
from unittest import mock

import pandas as pd

from trading import recm_backtest as bt

_CFG = {
    "apply_trade_costs": True,
    "include_slippage": True,
    "stop_loss_pct": -5.0,
    "min_bucket_samples": 5,
    "min_ic_samples": 15,
    "stop_sweep_candidates_pct": [-3.0, -5.0, -7.0, None],
    "mfe_capture_min_mfe_pct": 1.0,
    "include_60_band": True,
    "whipsaw_warn_rate_pct": 35.0,
}


def _supply(n: int = 80) -> pd.DataFrame:
    start = date(2025, 1, 2)
    return pd.DataFrame(
        {
            "date": [(start + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)],
            "foreign_net": [0] * n,
            "inst_net": [0] * n,
        }
    )


def _daily_after_entry(*, mae_pct: float, close_pct: float, n: int = 160) -> pd.DataFrame:
    """최근 평가(last-5) 다음 날 저가와 5일 만기 종가를 고정한다."""
    start = date(2025, 1, 2)
    entry_i = n - 1 - 5
    px = 10000.0
    rows = []
    for i in range(n):
        if i <= entry_i:
            close = high = low = px
        elif i == n - 1:
            close = px * (1.0 + close_pct / 100.0)
            low = min(close, px * (1.0 + mae_pct / 100.0))
            high = max(close, px)
        elif i == entry_i + 1:
            close = px
            low = px * (1.0 + mae_pct / 100.0)
            high = px
        else:
            close = high = low = px
        rows.append(
            {
                "date": (start + timedelta(days=i)).strftime("%Y%m%d"),
                "open": close,
                "high": high,
                "low": low,
                "close": close,
                "volume": 1000,
            }
        )
    return pd.DataFrame(rows)


def _rows(daily: pd.DataFrame) -> list[dict]:
    with mock.patch("trading.recm_backtest.exclusion_reason", return_value=""), mock.patch(
        "trading.recm_backtest.score_all",
        return_value={a: (4, "") for a in bt._RULE_ITEMS},
    ):
        return bt.backtest_stock("T", "테스트", daily, _supply(), "pullback", cfg=_CFG)


class WhipsawPathTest(unittest.TestCase):
    def test_false_stop_recovers(self) -> None:
        rows = _rows(_daily_after_entry(mae_pct=-5.5, close_pct=4.0))
        self.assertTrue(rows)
        row = rows[0]
        self.assertTrue(row["stopped5"])
        self.assertGreater(row["unstopped_ret_5d"], 0.0)
        self.assertTrue(row["whipsaw_recover_5d"])

    def test_real_stop_does_not_recover(self) -> None:
        rows = _rows(_daily_after_entry(mae_pct=-5.5, close_pct=-9.0))
        self.assertTrue(rows)
        row = rows[0]
        self.assertTrue(row["stopped5"])
        self.assertLess(row["unstopped_ret_5d"], 0.0)
        self.assertFalse(row["whipsaw_recover_5d"])


class MfeCaptureTest(unittest.TestCase):
    def test_capture_bounds(self) -> None:
        self.assertIsNone(bt.mfe_capture_pct(0.4, 0.5, min_mfe=1.0))
        self.assertEqual(bt.mfe_capture_pct(5.0, 10.0, min_mfe=1.0), 50.0)
        self.assertEqual(bt.mfe_capture_pct(-5.0, 5.0, min_mfe=1.0), -100.0)


class ExpectancyDiagnosticsTest(unittest.TestCase):
    def _frame(self) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "total": [65] * 6 + [75] * 6,
                "ret10": [2.0, 1.5, -1.0, -0.5, 1.0, -1.2, 1.0, -1.0, 0.5, -0.4, 0.8, -0.2],
                "mfe10": [4.0] * 12,
                "mae10": [-2.0] * 12,
                "stopped10": [False] * 12,
                "mfe_capture_10d": [50.0] * 12,
                "whipsaw_recover_10d": [False] * 12,
            }
        )

    def test_sixty_band_and_compat(self) -> None:
        text = bt.expectancy_by_score(self._frame(), 10, cfg=_CFG)
        self.assertIn("60~69점", text)
        self.assertIn("R:R", text)
        self.assertIn("PF", text)
        off = bt.expectancy_by_score(self._frame(), 10, cfg={**_CFG, "include_60_band": False})
        self.assertNotIn("60~69점", off)
        self.assertIn("70~79점", off)

    def test_zero_division_safe(self) -> None:
        df = pd.DataFrame(
            {
                "total": [75] * 5,
                "ret10": [1.0, 1.2, 0.8, 1.1, 0.9],
                "mfe10": [2.0] * 5,
                "mae10": [-1.0] * 5,
                "stopped10": [False] * 5,
            }
        )
        text = bt.expectancy_by_score(df, 10, cfg=_CFG)
        self.assertIn("R:R -", text)
        self.assertIn("PF -", text)


class StopSweepTest(unittest.TestCase):
    def test_best_ev_and_monotonic_stop_rate(self) -> None:
        # MAE -4 는 -3 에서만 손절, -6 은 -3/-5 손절, -9 는 -3/-5/-7 손절
        df = pd.DataFrame(
            {
                "entry_px": [10000.0] * 6,
                "mae_10d": [-4.0, -4.0, -6.0, -6.0, -9.0, -1.0],
                "unstopped_ret_10d": [3.0, -1.0, 2.5, -2.0, -8.0, 1.5],
            }
        )
        rows = bt.stop_sensitivity_summary(
            df, 10, stop_candidates=[-3.0, -5.0, -7.0, None], cfg={**_CFG, "min_bucket_samples": 5}
        )
        self.assertEqual(len(rows), 4)
        rates = [r["stop_rate_pct"] for r in rows]
        self.assertGreaterEqual(rates[0], rates[1])
        self.assertGreaterEqual(rates[1], rates[2])
        self.assertGreaterEqual(rates[2], rates[3])
        best = [r for r in rows if r["is_best_ev"]]
        self.assertEqual(len(best), 1)
        self.assertEqual(best[0]["expectancy_pct"], max(r["expectancy_pct"] for r in rows))

    def test_fail_safe_inputs(self) -> None:
        self.assertEqual(bt.stop_sensitivity_summary(pd.DataFrame(), 10, cfg=_CFG), [])
        old = pd.DataFrame({"mae10": [-6.0], "ret10": [-5.0]})
        self.assertEqual(bt.stop_sensitivity_summary(old, 10, cfg=_CFG), [])
        df = pd.DataFrame(
            {
                "entry_px": [10000.0, 0.0],
                "mae_10d": [-6.0, -6.0],
                "unstopped_ret_10d": [1.0, 1.0],
            }
        )
        rows = bt.stop_sensitivity_summary(
            df, 10, stop_candidates=["bad", float("nan"), -5.0, None], cfg=_CFG
        )
        self.assertEqual([r["stop_pct"] for r in rows], [-5.0, None])
        self.assertTrue(all(r["n"] == 1 for r in rows))

    def test_report_format_emoji_free(self) -> None:
        df = pd.DataFrame(
            {
                "total": [65] * 5,
                "ret10": [1.0, -1.0, 0.5, -0.4, 0.2],
                "mfe10": [3.0] * 5,
                "mae10": [-2.0] * 5,
                "stopped10": [False] * 5,
                "entry_px": [10000.0] * 5,
                "mae_10d": [-2.0] * 5,
                "unstopped_ret_10d": [1.0, -1.0, 0.5, -0.4, 0.2],
            }
        )
        text = "\n".join(
            [
                bt.format_score_diagnostics_block(df, 10, cfg=_CFG),
                bt.format_stop_sensitivity_block(
                    bt.stop_sensitivity_summary(df, 10, cfg=_CFG), horizon=10, cfg=_CFG
                ),
            ]
        )
        self.assertIn("====================", text)
        self.assertIn("[1]", text)
        self.assertIn("[2]", text)
        self.assertIn("*", text)
        self.assertIn("-", text)
        self.assertIn(">", text)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF]", text))


if __name__ == "__main__":
    unittest.main()
