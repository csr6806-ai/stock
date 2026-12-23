"""자동매수 최종 금액 사유와 완화된 지수 급락 기준.

python -m unittest tests.test_buy_amount_reason
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading.auto_buy import _rank_lines, format_buy_amount_reason, format_sizing_cap_summary
from trading.portfolio_manager import Portfolio
from tests.test_auto_buy_sizing_cap_reason import _BUY_CFG, _cand, _portfolio, _run_cascade
from trading import safety_guard as sg


class BuyAmountReasonTest(unittest.TestCase):
    def test_cascade_records_plain_amount_steps(self) -> None:
        c = _cand(stop=9400)
        out = _run_cascade(
            [c],
            budget=100_000_000,
            deposit=100_000_000,
            cfg={**_BUY_CFG, "max_deposit_first_tranche_ratio": 1.0 / 3.0},
            room=20_000_000,
            warmup=1.0,
            daily_left=None,
            price=10000,
        )
        cand = out[0]
        self.assertTrue(cand.ordered, cand.skip)
        titles = [step["title"] for step in cand.sizing_steps]
        self.assertIn("요청액", titles)
        self.assertIn("계좌 20% 여력", titles)
        self.assertIn("이번 회차 배정", titles)
        self.assertIn("주문 가능 금액", titles)
        text = "\n".join(format_buy_amount_reason(cand))
        self.assertIn("최종 매수 금액 선정", text)
        self.assertIn("전체 자산", text)
        self.assertIn("최종 주문", text)
        rank = "\n".join(_rank_lines(cand))
        self.assertIn("최종 매수 금액 선정", rank)
        summary = format_sizing_cap_summary(out, 100_000_000, _portfolio())
        self.assertIn("금액이 정해진 순서", summary)
        self.assertIn("계좌 20% 여력", summary)

    def test_skip_keeps_amount_reason(self) -> None:
        c = _cand(stop=9800)
        out = _run_cascade(
            [c],
            budget=50_000,
            deposit=50_000,
            cfg={**_BUY_CFG, "risk_sizing_enabled": False, "min_order_amount_krw": 100000},
            room=50_000,
            warmup=1.0,
            daily_left=None,
            price=10000,
        )
        cand = out[0]
        self.assertFalse(cand.ordered)
        self.assertTrue(cand.sizing_steps)
        text = "\n".join(_rank_lines(cand))
        self.assertIn("최종 매수 금액 선정", text)
        self.assertIn("미주문", text)
        self.assertNotIn("주문하지 않음", text)


class RelaxedIndexCrashTest(unittest.TestCase):
    def test_default_thresholds_are_relaxed(self) -> None:
        raw = json.loads(
            (Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(raw["safety_guard"]["index_drop_pct"], -3.0)
        self.assertEqual(raw["safety_guard"]["index_drop_any_pct"], -4.0)

    def test_own_market_blocks_at_minus_three_only(self) -> None:
        cfg = {"index_drop_pct": -3.0, "index_drop_any_pct": -4.0}
        mild = {"0": SimpleNamespace(kr_name="코스피", change_pct=-2.5), "10": SimpleNamespace(kr_name="코스닥", change_pct=-1.0)}
        hard = {"0": SimpleNamespace(kr_name="코스피", change_pct=-3.0), "10": SimpleNamespace(kr_name="코스닥", change_pct=-1.0)}
        other = {"0": SimpleNamespace(kr_name="코스피", change_pct=-1.0), "10": SimpleNamespace(kr_name="코스닥", change_pct=-3.5)}
        crash = {"0": SimpleNamespace(kr_name="코스피", change_pct=-1.0), "10": SimpleNamespace(kr_name="코스닥", change_pct=-4.0)}
        self.assertTrue(sg.check_index_crash(mild, "0", cfg).ok)
        self.assertFalse(sg.check_index_crash(hard, "0", cfg).ok)
        self.assertTrue(sg.check_index_crash(other, "0", cfg).ok)
        self.assertFalse(sg.check_index_crash(crash, "0", cfg).ok)

    def test_legacy_defaults_migrate(self) -> None:
        import tempfile
        import shutil
        from utils import settings as st

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
            default = root / "settings-default.json"
            settings = root / "settings.json"
            shutil.copy(src, default)
            raw = json.loads(default.read_text(encoding="utf-8"))
            raw["safety_guard"]["index_drop_pct"] = -2.0
            raw["safety_guard"]["index_drop_any_pct"] = -3.0
            settings.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            with mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings):
                cfg = st.get_safety_guard()
            self.assertEqual(cfg["index_drop_pct"], -3.0)
            self.assertEqual(cfg["index_drop_any_pct"], -4.0)
            saved = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(saved["safety_guard"]["index_drop_pct"], -3.0)
            self.assertEqual(saved["safety_guard"]["index_drop_any_pct"], -4.0)


if __name__ == "__main__":
    unittest.main()
