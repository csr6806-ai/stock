"""유예 매도 방향성 비대칭 드리프트 · open_guard · escalate 단위 테스트."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading.auto_sell import Holding, PendingSell, sort_pending_urgency
from utils import settings as st


class ClassifyDriftTest(unittest.TestCase):
    def test_signed_drift_pct(self) -> None:
        from trading import deferred_sell as ds

        self.assertAlmostEqual(ds._signed_drift_pct(10000, 9600), -4.0)
        self.assertAlmostEqual(ds._signed_drift_pct(10000, 10400), 4.0)
        self.assertEqual(ds._signed_drift_pct(0, 100), 0.0)
        self.assertEqual(ds._price_drift_pct(10000, 9600), 4.0)

    def test_gap_down_never_invalidates(self) -> None:
        from trading import deferred_sell as ds

        cfg = {
            "defer_down_escalate_pct": -2.0,
            "defer_up_invalidate_pct": 3.0,
        }
        risk = PendingSell("005930", "삼성전자", 10, 70000, 70000, 80, "위험 손절", 3, 10)
        action, detail = ds._classify_defer_drift(risk, 67200, cfg)  # -4%
        self.assertEqual(action, "escalate")
        self.assertIn("갭하락", detail)

        profit = PendingSell("005930", "삼성전자", 10, 70000, 70000, 80, "1차 익절", 1, 10)
        action2, _ = ds._classify_defer_drift(profit, 67200, cfg)
        self.assertEqual(action2, "escalate")

    def test_risk_gap_up_to_breakeven_invalidates(self) -> None:
        from trading import deferred_sell as ds

        cfg = {"defer_down_escalate_pct": -2.0, "defer_up_invalidate_pct": 3.0}
        # 손절 유예 스냅 65000 → 라이브 70000(+7.69%), 평단 70000 본절 회복
        risk = PendingSell("005930", "삼성전자", 10, 70000, 65000, 80, "위험 손절", 3, 10)
        action, detail = ds._classify_defer_drift(risk, 70000, cfg)
        self.assertEqual(action, "invalidate")
        self.assertIn("회복", detail)

    def test_profit_gap_up_keeps_for_rediagnose(self) -> None:
        from trading import deferred_sell as ds

        cfg = {"defer_down_escalate_pct": -2.0, "defer_up_invalidate_pct": 3.0}
        profit = PendingSell("005930", "삼성전자", 10, 70000, 70000, 80, "최종 익절", 3, 10)
        action, detail = ds._classify_defer_drift(profit, 72800, cfg)  # +4%
        self.assertEqual(action, "keep")
        self.assertIn("익절", detail)


class SettingsFallbackTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
        default = root / "settings-default.json"
        settings = root / "settings.json"
        shutil.copy(src, default)
        # settings.json 에서 신규 키 제거 · 구 키만 유지
        data = json.loads(default.read_text(encoding="utf-8"))
        asell = data.setdefault("auto_sell", {})
        asell["defer_invalidate_pct"] = 3.5
        for k in (
            "defer_up_invalidate_pct",
            "defer_down_escalate_pct",
            "defer_invalidate_up_pct",
            "defer_invalidate_down_pct",
            "defer_respect_open_guard",
        ):
            asell.pop(k, None)
        # default 에서도 제거해 merged 폴백 경로 검증
        def_data = json.loads(default.read_text(encoding="utf-8"))
        for k in (
            "defer_up_invalidate_pct",
            "defer_down_escalate_pct",
            "defer_invalidate_up_pct",
            "defer_invalidate_down_pct",
            "defer_respect_open_guard",
        ):
            def_data.get("auto_sell", {}).pop(k, None)
        default.write_text(json.dumps(def_data, ensure_ascii=False), encoding="utf-8")
        settings.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self._st_patch = mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings)
        self._st_patch.start()

    def tearDown(self) -> None:
        self._st_patch.stop()
        self._tmp.cleanup()

    def test_missing_keys_fallback(self) -> None:
        cfg = st.get_auto_sell_settings()
        self.assertAlmostEqual(cfg["defer_up_invalidate_pct"], 3.5)  # ← defer_invalidate_pct
        self.assertAlmostEqual(cfg["defer_down_escalate_pct"], -2.0)
        self.assertTrue(cfg["defer_respect_open_guard"])


class ActivateAsymmetricTest(unittest.TestCase):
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
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["auto_sell"]["defer_rediagnose"] = False
        data["auto_sell"]["defer_respect_open_guard"] = True
        settings.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def tearDown(self) -> None:
        self._patch_file.stop()
        self._st_patch.stop()
        self._tmp.cleanup()
        self._settings.cleanup()

    def _save(self, pending: PendingSell, source: str = "auto_sell") -> None:
        from trading import deferred_sell as ds

        with mock.patch.object(ds, "_note_signal"):
            ds.save_deferred(source=source, pending=[pending])

    def test_gap_down_escalates_not_invalidate(self) -> None:
        from trading import deferred_sell as ds

        p = PendingSell("005930", "삼성전자", 10, 70000, 70000, 80, "위험 손절", 3, 10)
        self._save(p, source="auto_sell")
        held = [Holding("005930", "삼성전자", 10, 67200, 70000)]  # -4%

        with (
            mock.patch.object(ds, "_note_signal") as note,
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
        set_pending.assert_called_once()
        pending = set_pending.call_args[0][0]
        self.assertTrue(pending[0].escalate)
        calls = " ".join(str(c) for c in note.call_args_list)
        self.assertIn("deferred_escalate", calls)
        self.assertNotIn("deferred_invalidated · 갭", calls)
        # 원본 source 보존
        self.assertTrue(any(c.args and c.args[0] == "auto_sell" for c in note.call_args_list))

    def test_open_guard_keeps_file_when_no_hard_floor(self) -> None:
        from trading import deferred_sell as ds

        p = PendingSell("005930", "삼성전자", 10, 70000, 70000, 80, "위험 손절", 3, 10)
        self._save(p)
        held = [Holding("005930", "삼성전자", 10, 69000, 70000)]  # -1.4% · hard_floor(-8%) 미이탈

        with (
            mock.patch.object(ds, "_note_signal"),
            mock.patch("trading.exit_policy.in_open_guard", return_value=True),
            mock.patch("trading.auto_sell.has_pending", return_value=False),
            mock.patch("trading.auto_sell.fetch_holdings", return_value=held),
            mock.patch("trading.auto_sell.set_pending") as set_pending,
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_blacklist.trade_block_reason", return_value=None),
        ):
            n = ds.activate_deferred_sells("http://host")

        self.assertEqual(n, 0)
        set_pending.assert_not_called()
        items = ds.list_deferred()
        self.assertEqual(len(items), 1)

    def test_report_format(self) -> None:
        from trading import deferred_sell as ds

        pending = [
            PendingSell("005930", "삼성전자", 10, 70000, 67200, 80, "위험 손절", escalate=True),
        ]
        text = ds.format_activate_report(
            1,
            1,
            [],
            pending,
            300,
            rediagnose=True,
            escalate_notes=["삼성전자(005930) -4.00%"],
        )
        self.assertIn("[1] 유예 매도 장개시 재검증 결과", text)
        self.assertIn("긴급 상향 1건", text)
        self.assertIn("갭하락 -> 최우선 진단", text)
        self.assertIn("갭 하락 손절 누락 차단", text)
        self.assertNotIn("🚨", text)
        self.assertNotIn("⚠️", text)


class UrgencyEscalateTest(unittest.TestCase):
    def test_escalate_sorts_first(self) -> None:
        a = PendingSell("A", "A", 1, 100, 90, 50, "비중 축소", escalate=True)
        b = PendingSell("B", "B", 1, 100, 50, 90, "절대 손절")  # tier 0 but not escalate
        c = PendingSell("C", "C", 1, 100, 110, 70, "최종 익절")
        ordered = sort_pending_urgency([c, b, a])
        self.assertEqual(ordered[0].code, "A")
        self.assertEqual(ordered[0].urgency_tier, 0)


if __name__ == "__main__":
    unittest.main()
