"""조건식 우선순위·전략 보유기한·중복 제거.
python -m unittest tests.test_condition_strategy
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from api.condition_catalog import parse_cond_seq_list
from api.ka10172 import fetch_condition_hits
from trading.condition_strategy import (
    count_business_days,
    evaluate_hold_expiry,
    is_entry_allowed_now,
    load_condition_names_file,
    match_strategy_key,
    pick_primary_cond_seq,
    reorder_cond_seqs,
    resolve_strategy_profile,
    save_position_strategy_meta,
)
from utils import settings as st


NAMES = {"0": "스윙추세", "3": "돌파단타", "4": "역매공파"}


class CondSeqDefaultTest(unittest.TestCase):
    def test_parse_and_default_cond_seq(self) -> None:
        self.assertEqual(parse_cond_seq_list("0,1,2,3,4"), ["0", "1", "2", "3", "4"])
        defaults = json.loads(Path(st.DEFAULT_FILE).read_text(encoding="utf-8"))
        self.assertEqual(defaults["auto_buy"]["cond_seq"], "0,1,2,3,4")
        self.assertEqual(defaults["auto_buy_schedule"]["cond_seq"], "0,1,2,3,4")


class PrimaryCondTest(unittest.TestCase):
    def test_danta_beats_reverse_and_swing(self) -> None:
        seqs = ["0", "3", "4"]
        primary, key, rank = pick_primary_cond_seq(seqs, names_map=NAMES)
        self.assertEqual(primary, "3")
        self.assertEqual(key, "단타")
        self.assertEqual(rank, 0)
        self.assertEqual(reorder_cond_seqs(seqs, names_map=NAMES), ["3", "4", "0"])


class HoldExpiryTest(unittest.TestCase):
    def test_danta_cutoff_and_exit(self) -> None:
        profile = resolve_strategy_profile(["3"], names_map=NAMES)
        self.assertTrue(is_entry_allowed_now(profile, "14:39")[0])
        self.assertFalse(is_entry_allowed_now(profile, "14:40")[0])
        meta = {"strategy_key": "단타", "bought_date": "2026-12-18"}
        self.assertFalse(evaluate_hold_expiry(meta, date(2026, 12, 18), "15:10")[0])
        should, reason, force = evaluate_hold_expiry(meta, date(2026, 12, 18), "15:15")
        self.assertTrue(should)
        self.assertIn("당일", reason)
        self.assertFalse(force)
        self.assertFalse(evaluate_hold_expiry(meta, date(2026, 12, 21), "09:10")[0])
        should, reason, force = evaluate_hold_expiry(meta, date(2026, 12, 21), "10:00")
        self.assertTrue(should)
        self.assertTrue(force)
        self.assertIn("10:00", reason)

    def test_reverse_and_swing_boundaries(self) -> None:
        bought = date(2026, 12, 14)  # Monday
        self.assertEqual(count_business_days(bought, date(2026, 12, 18)), 4)
        rev = {"strategy_key": "역매공파", "bought_date": bought.isoformat()}
        self.assertFalse(evaluate_hold_expiry(rev, date(2026, 12, 18), "15:15")[0])
        self.assertFalse(evaluate_hold_expiry(rev, date(2026, 12, 21), "09:50")[0])  # calendar 7, before 10:00
        self.assertTrue(evaluate_hold_expiry(rev, date(2026, 12, 21), "10:00")[0])  # calendar 7
        self.assertTrue(evaluate_hold_expiry(rev, date(2026, 12, 21), "15:15")[0])
        swing = {"strategy_key": "스윙", "bought_date": bought.isoformat()}
        self.assertEqual(count_business_days(bought, date(2026, 12, 25)), 8)
        self.assertEqual(count_business_days(date(2026, 12, 24), date(2026, 12, 29)), 2)
        self.assertFalse(evaluate_hold_expiry(swing, date(2026, 12, 25), "15:15")[0])
        self.assertFalse(evaluate_hold_expiry(swing, date(2026, 12, 28), "09:50")[0])  # calendar 14, before 10:00
        self.assertTrue(evaluate_hold_expiry(swing, date(2026, 12, 28), "11:00")[0])  # calendar 14
        self.assertTrue(evaluate_hold_expiry(swing, date(2026, 12, 28), "15:15")[0])


class MetaAndFailSafeTest(unittest.TestCase):
    def test_add_buy_keeps_shorter_hold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "meta.json"
            save_position_strategy_meta(
                "005930",
                {"strategy_key": "단타", "max_hold_bdays": 1, "matched_cond_seqs": ["3"]},
                path=path,
            )
            kept = save_position_strategy_meta(
                "005930",
                {"strategy_key": "스윙", "max_hold_bdays": 10, "matched_cond_seqs": ["0"]},
                path=path,
            )
            self.assertEqual(kept["strategy_key"], "단타")
            self.assertEqual(kept["max_hold_bdays"], 1)

    def test_rebuy_resets_bought_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "meta.json"
            save_position_strategy_meta(
                "000250",
                {
                    "strategy_key": "단타",
                    "bought_date": "2026-12-21",
                    "max_hold_bdays": 1,
                },
                path=path,
            )
            fresh = save_position_strategy_meta(
                "000250",
                {
                    "strategy_key": "단타",
                    "bought_date": "2026-12-28",
                    "max_hold_bdays": 1,
                },
                path=path,
                new_entry=True,
            )
            self.assertEqual(fresh["bought_date"], "2026-12-28")
            should, reason, _force = evaluate_hold_expiry(fresh, date(2026, 12, 28), "10:38")
            self.assertFalse(should)
            self.assertEqual(reason, "")

    def test_missing_names_and_failed_seq_do_not_crash(self) -> None:
        missing = Path("/tmp/condition_names_missing_for_test.json")
        if missing.exists():
            missing.unlink()
        self.assertEqual(load_condition_names_file(missing), {})
        self.assertEqual(match_strategy_key("", cfg={"profiles": {}}), "default")
        primary, key, _rank = pick_primary_cond_seq(["9"], names_map={})
        self.assertEqual(key, "default")
        self.assertEqual(primary, "9")

        def _fetch(seq):
            if seq == "3":
                raise RuntimeError("일시 오류")
            return [("005930", "삼성")]

        with mock.patch("api.ka10172.fetch_condition_stocks", side_effect=_fetch):
            hits = fetch_condition_hits(["0", "3", "4"])
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][0], "005930")
        self.assertEqual(hits[0][2], ["0", "4"])


class RunTotalDedupTest(unittest.TestCase):
    def test_run_total_analyzes_unique_codes_and_keeps_priority(self) -> None:
        hits = [
            ("000660", "SK", ["0"]),
            ("005930", "삼성", ["0", "3"]),
            ("035420", "NAVER", ["4"]),
        ]
        analyzed: list[str] = []

        def _chart(host, code, name, **_kw):
            analyzed.append(code)
            return SimpleNamespace(
                scored=True,
                code=code,
                name=name,
                plan={"stop": 1},
                metrics={},
                market="0",
                panic_buy=None,
                scale_in=None,
                sector_fit=None,
                raw_total=70,
                market_adjust=0,
                scale_adjust=0,
            )

        def _flow(host, code, name):
            return SimpleNamespace(has_any=True, label=name, stk_cd=code)

        with mock.patch("trading.recm_total.get_market_status", return_value={}), mock.patch(
            "trading.portfolio_manager.try_portfolio"
        ), mock.patch(
            "api.ka10172.fetch_condition_hits", return_value=hits
        ), mock.patch(
            "api.condition_catalog.condition_labels", return_value="multi"
        ), mock.patch(
            "trading.recm_total.evaluate_stock", side_effect=_chart
        ), mock.patch(
            "trading.recm_total.fetch_flow_data", side_effect=_flow
        ), mock.patch(
            "trading.recm_total.calculate_smart_score", return_value=SimpleNamespace(total=60)
        ), mock.patch(
            "trading.condition_strategy.load_condition_names_file", return_value=NAMES
        ), mock.patch(
            "trading.recm_total_rules.sort_ranked", side_effect=lambda items: items
        ), mock.patch(
            "trading.recm_total_rules.apply_recmtotal_rules"
        ), mock.patch(
            "trading.recm_total_gemini.enrich_recmtotal"
        ), mock.patch(
            "trading.recm_total_rules.apply_recmtotal_timing_rules"
        ):
            from trading.recm_total import run_total

            result = run_total("host", "0,3,4", max_stocks=2, log_source=None)
        self.assertEqual(analyzed, ["005930", "035420"])
        self.assertEqual(len(analyzed), len(set(analyzed)))
        self.assertEqual(result.found, 3)


if __name__ == "__main__":
    unittest.main()
