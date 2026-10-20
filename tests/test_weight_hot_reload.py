"""가중치 Hot-Reload (WeightConfigManager · setweight 명령 · 계산 시 동적 반영).  python -m unittest tests.test_weight_hot_reload"""

import json
import os
import tempfile
import unittest
from pathlib import Path

from telegram.commands.weight_cmd import handle_weight, parse_weight_args
from trading import total_score as ts
from trading.weight_config import DEFAULT_WEIGHTS, WeightConfigManager, WeightValidationError


class _IsolatedManager(unittest.TestCase):
    """싱글톤을 임시 settings.json 을 쓰는 인스턴스로 바꿔 실제 설정 파일을 건드리지 않는다."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.settings = tmp / "settings.json"
        self.default = tmp / "settings-default.json"
        self.default.write_text(json.dumps({"total_score": {"weights": DEFAULT_WEIGHTS}, "other": 1}), encoding="utf-8")
        self.manager = WeightConfigManager.isolated(self.settings, self.default)
        self._saved = WeightConfigManager._instance
        WeightConfigManager._instance = self.manager

    def tearDown(self) -> None:
        WeightConfigManager._instance = self._saved
        self._tmp.cleanup()

    def saved_weights(self) -> dict:
        return json.loads(self.settings.read_text(encoding="utf-8"))["total_score"]["weights"]


class ManagerTest(_IsolatedManager):
    def test_singleton(self) -> None:
        self.assertIs(WeightConfigManager(), WeightConfigManager())

    def test_defaults_when_no_settings(self) -> None:
        self.assertEqual(self.manager.get(), DEFAULT_WEIGHTS)
        self.assertEqual(self.manager.source, "기본값")

    def test_update_applies_and_persists(self) -> None:
        before, after = self.manager.update({"supply": 0.50, "chart": 0.30})
        self.assertEqual(before, DEFAULT_WEIGHTS)
        self.assertAlmostEqual(after["supply"], 0.50)
        self.assertAlmostEqual(self.manager.get()["chart"], 0.30)
        self.assertAlmostEqual(self.saved_weights()["supply"], 0.50)
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(data["other"], 1)

    def test_reload_after_restart(self) -> None:
        self.manager.update({"supply": 0.50, "chart": 0.30})
        fresh = WeightConfigManager.isolated(self.settings, self.default)
        self.assertAlmostEqual(fresh.get()["supply"], 0.50)

    def test_file_edit_detected_by_mtime(self) -> None:
        self.manager.update({"supply": 0.50, "chart": 0.30})
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        data["total_score"]["weights"] = {**DEFAULT_WEIGHTS, "supply": 0.45, "chart": 0.35}
        self.settings.write_text(json.dumps(data), encoding="utf-8")
        st = self.settings.stat()
        os.utime(self.settings, (st.st_atime, st.st_mtime + 5))
        self.manager._checked = 0.0
        self.assertAlmostEqual(self.manager.get()["supply"], 0.45)

    def test_bad_sum_rejected_without_change(self) -> None:
        self.manager.update({"supply": 0.50, "chart": 0.30})
        snapshot = self.settings.read_bytes()
        with self.assertRaises(WeightValidationError) as ctx:
            self.manager.update({"supply": 0.45})
        self.assertIn("가중치 총합이 100%가 아닙니다 (현재 합계: 95%)", str(ctx.exception))
        self.assertAlmostEqual(self.manager.get()["supply"], 0.50)
        self.assertEqual(self.settings.read_bytes(), snapshot)

    def test_unknown_key_rejected(self) -> None:
        with self.assertRaises(WeightValidationError):
            self.manager.update({"news": 0.1})
        self.assertFalse(self.settings.exists())

    def test_broken_file_falls_back_to_defaults(self) -> None:
        self.settings.write_text(json.dumps({"total_score": {"weights": {**DEFAULT_WEIGHTS, "supply": 0.9}}}), encoding="utf-8")
        self.assertEqual(self.manager.get(), DEFAULT_WEIGHTS)
        self.assertEqual(self.manager.source, "기본값(설정 오류)")


class ParseTest(unittest.TestCase):
    def test_full_percent(self) -> None:
        out = parse_weight_args("flow=55 chart=25 sector=5 market=5 liquidity=5 event=5")
        for key, value in DEFAULT_WEIGHTS.items():
            self.assertAlmostEqual(out[key], value)

    def test_aliases_percent_sign_and_fraction(self) -> None:
        self.assertAlmostEqual(parse_weight_args("수급=50% 차트:30")["supply"], 0.50)
        out = parse_weight_args("supply=0.55 chart=0.25 sector=0.05 market=0.05 liquidity=0.05 catalyst=0.05")
        self.assertAlmostEqual(out["event"], 0.05)

    def test_rejects_unknown_duplicate_and_garbage(self) -> None:
        for bad in ("news=10", "flow=50 supply=50", "flow=abc", "flow 50", ""):
            with self.assertRaises(WeightValidationError, msg=bad):
                parse_weight_args(bad)


class CommandTest(_IsolatedManager):
    def test_success_reply_table(self) -> None:
        reply = handle_weight("/setweight flow=50 chart=30 sector=5 market=5 liquidity=5 event=5")
        self.assertIn("변경 완료", reply)
        self.assertIn("* 수급: 55% -> 50% (-5%p)", reply)
        self.assertIn("* 섹터: 5% (변경 없음)", reply)
        self.assertIn("* 합계: 100%", reply)
        self.assertAlmostEqual(self.saved_weights()["chart"], 0.30)

    def test_bad_sum_reply(self) -> None:
        reply = handle_weight("setweight flow=50 chart=25 sector=5 market=5 liquidity=5 event=5")
        self.assertTrue(reply.startswith("[ERR]"))
        self.assertIn("현재 합계: 95%", reply)
        self.assertIn("변경하지 않았습니다", reply)
        self.assertFalse(self.settings.exists())
        self.assertEqual(self.manager.get(), DEFAULT_WEIGHTS)

    def test_unknown_key_reply(self) -> None:
        reply = handle_weight("setweight foo=10")
        self.assertTrue(reply.startswith("[ERR]"))
        self.assertIn("알 수 없는 항목 'foo'", reply)

    def test_show_and_reset(self) -> None:
        self.assertIn("* 수급: 55%", handle_weight("weight"))
        handle_weight("setweight flow=50 chart=30")
        reply = handle_weight("setweight reset")
        self.assertIn("기본값 복원", reply)
        self.assertEqual(self.manager.get(), DEFAULT_WEIGHTS)

    def test_dispatch_routes(self) -> None:
        from telegram.commands.dispatch import dispatch_command

        self.assertIn("* 수급: 55%", dispatch_command("/weight"))


class LiveScoreTest(_IsolatedManager):
    def test_calculation_uses_new_weights_without_restart(self) -> None:
        kw = dict(sector_100=50, market_100=50, liquidity=50, event_catalyst=50)
        before = ts.calculate_total_score(90, 40, **kw)
        self.manager.update({"supply": 0.25, "chart": 0.55})
        after = ts.calculate_total_score(90, 40, **kw)
        self.assertAlmostEqual(after.w_chart, 0.55)
        self.assertAlmostEqual(after.base_weights["supply"], 0.25)
        self.assertGreater(after.weighted, before.weighted)
        self.assertAlmostEqual(ts.W_CHART, 0.55)
        self.assertIn("차트55%", ts.weights_text())


if __name__ == "__main__":
    unittest.main()
