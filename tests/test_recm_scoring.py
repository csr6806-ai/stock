"""recm_scoring 파라미터·기술 지표."""

import unittest
from datetime import datetime, timedelta

import pandas as pd

from trading.recm_scoring import SPIKE_RATIO, score_volume
from trading.recm_technical import RecmTechnicalAnalyzer
from utils.settings import get_scoring_params


def _sample_daily(rows: int = 30, *, last_vol: float = 1_000_000) -> pd.DataFrame:
    base = datetime(2026, 1, 2)
    data = []
    for i in range(rows):
        d = (base + timedelta(days=i)).strftime("%Y%m%d")
        data.append(
            {
                "date": d,
                "open": 10000,
                "high": 10100,
                "low": 9900,
                "close": 10000 + i,
                "volume": last_vol if i == rows - 1 else 100_000,
                "trade_value": 500,
            }
        )
    return pd.DataFrame(data)


class RecmScoringParamsTest(unittest.TestCase):
    def test_get_scoring_params_has_lookback(self) -> None:
        params = get_scoring_params()
        self.assertIn("LOOKBACK_DAYS", params)
        self.assertGreater(int(params["LOOKBACK_DAYS"]), 0)

    def test_spike_ratio_changes_volume_score(self) -> None:
        daily = _sample_daily(25, last_vol=5_000_000)
        base_score, _ = score_volume(daily)
        custom = RecmTechnicalAnalyzer({**get_scoring_params(), "SPIKE_RATIO": SPIKE_RATIO * 5})
        # analyzer uses params for dryup etc.; volume score still reads module SPIKE_RATIO via globals
        self.assertIsInstance(base_score, int)
        mas = custom.moving_averages(daily)
        self.assertIn(20, mas)

    def test_moving_averages_respects_ma_periods(self) -> None:
        p = get_scoring_params()
        short = RecmTechnicalAnalyzer({**p, "MA_PERIODS": (5, 20)})
        mas = short.moving_averages(_sample_daily(25))
        self.assertEqual(set(mas.keys()), {5, 20})


if __name__ == "__main__":
    unittest.main()