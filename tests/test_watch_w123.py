"""W1 watch_real mode · W2 deferred sell · W3 kis watch 조건 게이트.  python -m unittest tests.test_watch_w123"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from telegram.commands.sched_cmd import handle_sched
from trading.auto_sell import PendingSell
from trading.watch_screener import ConditionHit
from utils import settings as st


class _IsolatedSettings(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        src_default = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
        self.default = root / "settings-default.json"
        self.settings = root / "settings.json"
        shutil.copy(src_default, self.default)
        self._patch = mock.patch.multiple(st, DEFAULT_FILE=self.default, SETTINGS_FILE=self.settings)
        self._patch.start()
        st.bootstrap_json(self.settings, json.loads(self.default.read_text(encoding="utf-8")))

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()


class WatchRealModeTest(_IsolatedSettings):
    def test_jobs_default_account_modes(self) -> None:
        jobs = st.get_watch_real_jobs()
        by_acc = {}
        times = {}
        for account, hhmm, mode in jobs:
            by_acc.setdefault(account, set()).add(mode)
            times.setdefault(account, []).append(hhmm)
        self.assertIn("anal", by_acc.get("한투", set()))
        self.assertIn("anal", by_acc.get("삼증", set()))
        self.assertEqual(sorted(times.get("삼증", [])), ["08:15", "16:00", "18:00"])
        self.assertEqual(sorted(times.get("한투", [])), ["08:30", "17:00", "19:00", "20:00"])

    def test_legacy_times_only_eval(self) -> None:
        """mode·account_modes 없으면 전역 mode(기본 eval) — 계좌별 mode 미지정."""
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        data["watch_real_schedule"] = {
            "enabled": True,
            "mode": "eval",
            "account_modes": {},
            "accounts": {"한투": ["10:00"]},
        }
        self.settings.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        jobs = st.get_watch_real_jobs()
        self.assertEqual(jobs, [("한투", "10:00", "eval")])

    def test_sched_set_mode(self) -> None:
        out = handle_sched(["set", "real.삼증", "mode", "anal"])
        self.assertIn("변경 완료", out)
        self.assertEqual(st.get_watch_real_schedule_full()["account_modes"].get("삼증"), "anal")
        out2 = handle_sched(["set", "real", "mode", "anal"])
        self.assertIn("변경 완료", out2)
        self.assertEqual(st.get_watch_real_schedule_full()["mode"], "anal")


class DeferredSellTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "deferred_sells.json"
        self._patch_file = mock.patch("trading.deferred_sell._FILE", self.path)
        self._patch_file.start()
        self._settings = tempfile.TemporaryDirectory()
        root = Path(self._settings.name)
        src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
        default = root / "settings-default.json"
        settings = root / "settings.json"
        shutil.copy(src, default)
        self._st_patch = mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings)
        self._st_patch.start()
        st.bootstrap_json(settings, json.loads(default.read_text(encoding="utf-8")))

    def tearDown(self) -> None:
        self._patch_file.stop()
        self._st_patch.stop()
        self._tmp.cleanup()
        self._settings.cleanup()

    def _pending(self, code: str = "005930", qty: int = 10) -> PendingSell:
        return PendingSell(
            code=code,
            name="삼성전자",
            qty=qty,
            avg_price=70000,
            price=71000,
            score=72,
            sell_type="비중 축소 1/3",
            thirds=1,
            held_qty=qty,
            step_from=0,
            step_to=1,
            base_qty=qty,
        )

    def test_save_when_closed(self) -> None:
        from trading import deferred_sell as ds

        with mock.patch.object(ds, "_note_signal"):
            defer_id = ds.save_deferred(
                source="watch_sell",
                pending=[self._pending()],
                closed_reason="장 마감",
                codes=["005930"],
            )
        self.assertTrue(defer_id)
        items = ds.list_deferred()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], defer_id)
        self.assertEqual(items[0]["orders"][0]["code"], "005930")

    def test_activate_revalidate(self) -> None:
        from trading import deferred_sell as ds
        from trading.auto_sell import Holding

        # 스냅샷 경로 검증 — 재진단 OFF
        data = json.loads(st.SETTINGS_FILE.read_text(encoding="utf-8"))
        data.setdefault("auto_sell", {})["defer_rediagnose"] = False
        st.SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        with mock.patch.object(ds, "_note_signal"):
            ds.save_deferred(source="watch_sell", pending=[self._pending("005930", 10), self._pending("000660", 5)])

        held = [Holding("005930", "삼성전자", 8, 71000, 70000)]  # 000660 미보유

        with (
            mock.patch.object(ds, "_note_signal"),
            mock.patch("trading.exit_policy.in_open_guard", return_value=False),
            mock.patch("trading.auto_sell.has_pending", return_value=False),
            mock.patch("trading.auto_sell.fetch_holdings", return_value=held),
            mock.patch("trading.auto_sell.clear_pending"),
            mock.patch("trading.auto_sell.set_pending") as set_pending,
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_blacklist.trade_block_reason", return_value=None),
        ):
            n = ds.activate_deferred_sells("http://host")
        self.assertEqual(n, 1)
        args = set_pending.call_args[0][0]
        self.assertEqual(len(args), 1)
        self.assertEqual(args[0].code, "005930")
        self.assertEqual(args[0].qty, 8)  # min(요청10, 보유8)
        self.assertEqual(ds.list_deferred(), [])

    def test_ttl_expired(self) -> None:
        from trading import deferred_sell as ds

        with mock.patch.object(ds, "_note_signal"):
            defer_id = ds.save_deferred(source="watch_sell", pending=[self._pending()])
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["items"][0]["expires_at"] = (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds")
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        with (
            mock.patch.object(ds, "_note_signal") as note,
            mock.patch("trading.exit_policy.in_open_guard", return_value=False),
            mock.patch("trading.auto_sell.has_pending", return_value=False),
            mock.patch("trading.auto_sell.fetch_holdings", return_value=[]),
            mock.patch("telegram.tel_send.send_message"),
        ):
            n = ds.activate_deferred_sells("http://host")
        self.assertEqual(n, 0)
        self.assertTrue(any("deferred_expired" in str(c) for c in note.call_args_list))
        self.assertEqual(ds.list_deferred(), [])


class KisWatchGateTest(unittest.TestCase):
    def test_recm_excludes_unpassed(self) -> None:
        from kis.kis_watch_screen import KisWatchScreen, format_kis_watch_recm

        passed = ConditionHit("005930", "삼성전자", signals=["골든크로스"])
        failed = ConditionHit("000660", "SK하이닉스", misses=["GC MA5≤MA20"])
        chart = StockScoreStub("005930", "삼성전자", 70)
        flow = FlowDataStub("005930", "삼성전자")
        item = KisTotalStub(chart, flow, 75)

        screen = KisWatchScreen(hits=[passed, failed], ranked=[item])
        text = format_kis_watch_recm(screen)
        self.assertIn("삼성전자", text)
        self.assertIn("조건 미통과", text)
        self.assertIn("SK하이닉스", text)

    def test_buy_skips_unpassed_codes(self) -> None:
        from kis import kis_watch_buy as kb
        from trading.watchlist_manager import WatchItem

        items = [
            WatchItem("005930", "삼성전자", "2026-01-01T00:00:00"),
            WatchItem("000660", "SK하이닉스", "2026-01-01T00:00:00"),
        ]
        passed = ConditionHit("005930", "삼성전자", signals=["골든크로스"])
        failed = ConditionHit("000660", "SK하이닉스", misses=["GC MA5≤MA20"])
        chart = StockScoreStub("005930", "삼성전자", 80)
        flow = FlowDataStub("005930", "삼성전자")
        ranked_item = KisTotalStub(chart, flow, 80)

        from kis.kis_watch_screen import KisWatchScreen

        fake_screen = KisWatchScreen(hits=[passed, failed], ranked=[ranked_item])

        with (
            mock.patch("kis.kis_watch_buy.screen_watchlist_kis", return_value=fake_screen),
            mock.patch("kis.kis_watch_buy._deposit", return_value=5_000_000),
            mock.patch("kis.kis_watch_buy.get_watch_settings", return_value={"min_score": 60, "top_n": 3}),
            mock.patch("kis.kis_watch_buy.get_auto_buy_settings", return_value={"max_stocks": 3}),
            mock.patch("kis.kis_watch_buy.inquire_price", return_value={"output": {"stck_prpr": "70000"}}),
            mock.patch("kis.kis_watch_buy.inquire_psbl_buy_qty", return_value=10),
            mock.patch("kis.kis_watch_buy.order_cash_buy", return_value=mock.Mock(order_no="ORD1")),
            mock.patch("kis.kis_watch_buy.record_buy_decisions"),
            mock.patch("kis.kis_watch_buy._log_condition_skips"),
            mock.patch("time.sleep"),
        ):
            result = kb.run_kis_watch_buy(1_000_000, items)

        codes = {r.code for r in result.ranked}
        self.assertIn("005930", codes)
        self.assertNotIn("000660", codes)


class StockScoreStub:
    def __init__(self, code: str, name: str, raw: int) -> None:
        self.code = code
        self.name = name
        self.raw_total = raw
        self.metrics = {"close": 70000}


class FlowDataStub:
    def __init__(self, code: str, name: str) -> None:
        self.stk_cd = code
        self.stk_nm = name

    @property
    def label(self) -> str:
        return f"{self.stk_nm}({self.stk_cd})"


class KisTotalStub:
    def __init__(self, chart, data, total: int) -> None:
        self.chart = chart
        self.data = data
        self._total = total

    @property
    def total(self) -> int:
        return self._total

    def score_breakdown(self):
        return mock.Mock(total=self._total, supply_100=50, chart_100=50, aux_100=0)


if __name__ == "__main__":
    unittest.main()
