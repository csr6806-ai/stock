"""매수 미체결 reconcile · auto purge. python -m unittest tests.test_buy_reconcile_purge"""

from __future__ import annotations

import unittest
from unittest import mock


class BuyTimeMigrateTest(unittest.TestCase):
    def test_legacy_off_promotes_to_default_market(self) -> None:
        from utils import settings as st

        fake = {
            "buy_time": {"timeout_sec": 0, "mode": "off"},
            "auto_buy": {"limit_followup": True},
        }
        with (
            mock.patch.object(st, "load_settings", return_value=fake),
            mock.patch.object(
                st,
                "load_json",
                side_effect=lambda path, *a, **k: (
                    {"buy_time": {"timeout_sec": 20, "mode": "market", "reconcile_min_age_sec": 30}, "auto_buy": {"limit_followup": True}}
                    if "settings-default" in str(path)
                    else {}
                ),
            ),
            mock.patch.object(st, "save_settings") as save,
        ):
            sec, mode = st.get_buy_time_settings()
        self.assertEqual(sec, 20)
        self.assertEqual(mode, "market")
        save.assert_called()
        saved = save.call_args[0][0]
        self.assertEqual(saved["buy_time"]["mode"], "market")
        self.assertEqual(saved["buy_time"]["timeout_sec"], 20)


class ReconcileBuysTest(unittest.TestCase):
    def test_schedules_aged_buy_unfilled(self) -> None:
        from trading.buy_followup import _tracked_ord, reconcile_unfilled_buys

        _tracked_ord.clear()
        rows = [
            {
                "ord_no": "0152198",
                "stk_cd": "A031820",
                "stk_nm": "아이티센씨티에스",
                "oso_qty": "30",
                "ord_pric": "5810",
                "io_tp_nm": "+매수",
                "tm": "000000",  # age large → ok
            }
        ]
        with (
            mock.patch("trading.buy_followup.get_buy_time_settings", return_value=(20, "market")),
            mock.patch(
                "trading.buy_followup.get_buy_followup_guards",
                return_value={"enabled": True, "reconcile_min_age_sec": 0},
            ),
            mock.patch("trading.buy_followup._fetch_oso", return_value=rows),
            mock.patch("trading.buy_followup._holding_qty", return_value=16),
            mock.patch("trading.buy_followup.schedule_buy_followup") as sched,
        ):
            n = reconcile_unfilled_buys("https://host")
        self.assertEqual(n, 1)
        job = sched.call_args[0][0]
        self.assertEqual(job.stk_cd, "031820")
        self.assertEqual(job.ord_qty, 30)
        self.assertEqual(job.ord_uv, 5810)
        self.assertEqual(job.strategy, "buy_reconcile")


class AutoPurgeTest(unittest.TestCase):
    def test_purge_clears_local_and_blacklists(self) -> None:
        from telegram.commands import auto_cmd

        stop = mock.Mock(stk_cd="020560", stk_nm="아시아나항공")
        with (
            mock.patch.object(auto_cmd.auto_stop, "remove_stop", return_value=stop),
            mock.patch.object(auto_cmd.fractional, "reset", return_value=None),
            mock.patch("trading.watchlist_manager.manager.remove", return_value=None),
            mock.patch(
                "utils.stock_lookup.resolve_stk_cd_query",
                return_value=("020560", None),
            ),
            mock.patch(
                "utils.stock_blacklist.add_code",
                return_value=(True, "블랙리스트에 추가했습니다: 020560"),
            ),
        ):
            msg = auto_cmd._handle_purge("아시아나항공")
        self.assertIn("auto purge", msg)
        self.assertIn("020560", msg)
        self.assertIn("블랙리스트", msg)
        self.assertIn("증권사 잔고", msg)


if __name__ == "__main__":
    unittest.main()
