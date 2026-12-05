"""전략 임계값 외부화 (utils.config_loader · config/data/scoring_params.json · params/setparam 명령).
python -m unittest tests.test_config_loader"""

import importlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from telegram.commands import dispatch  # noqa: F401 — 실제 모듈 등록(bind)이 테스트용 registry 패치보다 먼저 일어나야 함
from trading import market_analyzer, recm_scoring  # noqa: F401
from utils import config_loader as cl


def _namespace() -> dict:
    return {"LOOKBACK_DAYS": 60, "SPIKE_RATIO": 3.0, "PENALTY": -10, "BAND": (15.0, 25.0), "NAME": "x"}


KEYS = ("LOOKBACK_DAYS", "SPIKE_RATIO", "PENALTY", "BAND")


class _TmpParamsMixin:
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "scoring_params.json"
        self._patches = [
            mock.patch.object(cl, "PARAMS_FILE", self.path),
            mock.patch.object(cl, "_registry", {}),
            mock.patch.object(cl, "_RECHECK_SEC", 0.0),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def write(self, data: dict) -> None:
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class ScoringParamsTest(unittest.TestCase):
    def test_defaults_when_section_missing(self) -> None:
        p = cl.ScoringParams("demo", {k: _namespace()[k] for k in KEYS}, {})
        self.assertEqual((p.LOOKBACK_DAYS, p.SPIKE_RATIO, p.PENALTY, p.BAND), (60, 3.0, -10, (15.0, 25.0)))
        self.assertEqual(p.errors, [])

    def test_override_and_coercion(self) -> None:
        defaults = {k: _namespace()[k] for k in KEYS}
        p = cl.ScoringParams("demo", defaults, {"LOOKBACK_DAYS": 40.0, "SPIKE_RATIO": 2, "BAND": [10, 20]})
        self.assertEqual(p.LOOKBACK_DAYS, 40)
        self.assertIsInstance(p.LOOKBACK_DAYS, int)
        self.assertEqual(p.SPIKE_RATIO, 2.0)
        self.assertIsInstance(p.SPIKE_RATIO, float)
        self.assertEqual(p.BAND, (10.0, 20.0))
        self.assertEqual(p.overridden(), {"LOOKBACK_DAYS": (60, 40), "SPIKE_RATIO": (3.0, 2.0), "BAND": ((15.0, 25.0), (10.0, 20.0))})

    def test_invalid_values_keep_default_and_report(self) -> None:
        defaults = {k: _namespace()[k] for k in KEYS}
        bad = {
            "LOOKBACK_DAYS": 0,  # 기간은 1 이상
            "SPIKE_RATIO": "3.0",  # 문자열
            "PENALTY": 5,  # 감점은 부호 유지 (0 이하)
            "BAND": [25, 15],  # 구간은 오름차순
            "TYPO_KEY": 1,
        }
        p = cl.ScoringParams("demo", defaults, bad)
        self.assertEqual((p.LOOKBACK_DAYS, p.SPIKE_RATIO, p.PENALTY, p.BAND), (60, 3.0, -10, (15.0, 25.0)))
        self.assertEqual(len(p.errors), 5)
        self.assertTrue(any("TYPO_KEY" in e for e in p.errors))

    def test_validate_rejects_bool_nan_and_wrong_length(self) -> None:
        with self.assertRaises(cl.ParamValidationError):
            cl.validate_value("X_DAYS", 5, True)
        with self.assertRaises(cl.ParamValidationError):
            cl.validate_value("RATIO", 1.5, float("nan"))
        with self.assertRaises(cl.ParamValidationError):
            cl.validate_value("BAND", (1.0, 2.0), [1, 2, 3])
        self.assertEqual(cl.validate_value("PENALTY", -10, 0), 0)


class BindReloadTest(_TmpParamsMixin, unittest.TestCase):
    def test_bind_creates_file_with_defaults_and_assigns_module_globals(self) -> None:
        ns = _namespace()
        params = cl.bind("demo", ns, KEYS)
        self.assertIs(ns["PARAMS"], params)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["demo"]["LOOKBACK_DAYS"], 60)
        self.assertEqual(saved["demo"]["BAND"], [15.0, 25.0])
        self.assertNotIn("NAME", saved["demo"])

    def test_bind_applies_json_and_reload_replaces(self) -> None:
        self.write({"demo": {"LOOKBACK_DAYS": 30, "PENALTY": -5}})
        ns = _namespace()
        derived = []
        cl.bind("demo", ns, KEYS, derive=lambda g: derived.append(g["PENALTY"]))
        self.assertEqual((ns["LOOKBACK_DAYS"], ns["PENALTY"]), (30, -5))
        self.write({"demo": {"LOOKBACK_DAYS": 20}})
        changes = cl.reload_params()
        self.assertEqual(changes, {"demo": {"LOOKBACK_DAYS": (30, 20), "PENALTY": (-5, -10)}})
        self.assertEqual((ns["LOOKBACK_DAYS"], ns["PENALTY"], ns["PARAMS"].LOOKBACK_DAYS), (20, -10, 20))
        self.assertEqual(derived, [-5, -10])

    def test_corrupt_file_keeps_last_good_values(self) -> None:
        self.write({"demo": {"LOOKBACK_DAYS": 30}})
        ns = _namespace()
        cl.bind("demo", ns, KEYS)
        self.path.write_text("{broken", encoding="utf-8")  # 저장 도중·편집 중 깨진 파일
        with self.assertLogs("ai_stock.file_io", level="WARNING"):
            cl.reload_params()
        self.assertEqual(ns["LOOKBACK_DAYS"], 30)

    def test_maybe_reload_only_when_file_changes(self) -> None:
        ns = _namespace()
        cl.bind("demo", ns, KEYS)
        self.assertFalse(cl.maybe_reload())
        time.sleep(0.02)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["demo"]["SPIKE_RATIO"] = 2.5
        self.write(data)
        import os

        os.utime(self.path, (time.time() + 5, time.time() + 5))
        self.assertTrue(cl.maybe_reload())
        self.assertEqual(ns["SPIKE_RATIO"], 2.5)
        self.assertFalse(cl.maybe_reload())


class SetParamTest(_TmpParamsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.ns = _namespace()
        cl.bind("demo", self.ns, KEYS)
        self.other = {"LOOKBACK_DAYS": 60, "OTHER_PTS": 5}
        cl.bind("other", self.other, ("LOOKBACK_DAYS", "OTHER_PTS"))

    def test_set_param_saves_and_applies(self) -> None:
        section, key, old, new = cl.set_param("demo.spike_ratio", "2.5")
        self.assertEqual((section, key, old, new), ("demo", "SPIKE_RATIO", 3.0, 2.5))
        self.assertEqual(self.ns["SPIKE_RATIO"], 2.5)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["demo"]["SPIKE_RATIO"], 2.5)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["scoring_params.json"])

    def test_unique_key_without_section_and_tuple_value(self) -> None:
        self.assertEqual(cl.set_param("OTHER_PTS", "7")[1:], ("OTHER_PTS", 5, 7))
        self.assertEqual(cl.set_param("BAND", "12,30")[3], (12.0, 30.0))

    def test_rejects_without_writing(self) -> None:
        before = self.path.read_text(encoding="utf-8")
        for target, raw in (("LOOKBACK_DAYS", "10"), ("demo.NOPE", "1"), ("demo.PENALTY", "3"), ("nosuch.X", "1"), ("demo.LOOKBACK_DAYS", "abc")):
            with self.assertRaises(cl.ParamValidationError, msg=target):
                cl.set_param(target, raw)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(self.ns["LOOKBACK_DAYS"], 60)

    def test_reset(self) -> None:
        cl.set_param("demo.LOOKBACK_DAYS", "40")
        cl.set_param("OTHER_PTS", "9")
        changes = cl.reset_params("demo")
        self.assertEqual(changes, {"demo": {"LOOKBACK_DAYS": (40, 60)}})
        self.assertEqual(self.other["OTHER_PTS"], 9)
        cl.reset_params()
        self.assertEqual(self.other["OTHER_PTS"], 5)


class RealModulesTest(unittest.TestCase):
    """recm_scoring · market_analyzer 가 등록되고, 다른 모듈이 상수 사본을 들고 있지 않은지."""

    def setUp(self) -> None:
        from trading import market_analyzer, recm_scoring

        self.ma, self.rs = market_analyzer, recm_scoring
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "scoring_params.json"

    def tearDown(self) -> None:
        cl.reload_params()  # 실제 파일 값으로 복구
        self._tmp.cleanup()

    def test_registered_sections(self) -> None:
        self.assertIn("recm_scoring", cl.sections())
        self.assertIn("market_analyzer", cl.sections())
        self.assertEqual(len(self.rs.PARAMS.values()), len(self.rs.PARAMS.defaults))
        self.assertEqual(len(self.ma.PARAMS.values()), len(self.ma.PARAMS.defaults))
        self.assertIn("LOOKBACK_DAYS", self.rs.PARAMS.values())
        self.assertIn("TREND_UP_PTS", self.ma.PARAMS.values())
        self.assertNotIn("FLOW_BUY_PTS", self.ma.PARAMS.values())  # 파생 별칭

    def test_reload_changes_live_scoring(self) -> None:
        with mock.patch.object(cl, "PARAMS_FILE", self.path):
            self.path.write_text(json.dumps({"market_analyzer": {"FLOW_STRONG_BUY_PTS": 8, "SUPPLY_STRONG_ABS": 4000}}), encoding="utf-8")
            cl.reload_params()
            pts, net, _ = self.ma.score_supply(4500, 0)  # 4500×1.2 = 5400 > 4000
            self.assertEqual(pts, 8)
            self.assertEqual(self.ma.FLOW_BUY_PTS, 8)
        cl.reload_params()
        self.assertEqual(self.ma.score_supply(4500, 0)[0], self.ma.FLOW_STRONG_BUY_PTS)

    def test_importers_read_live_values(self) -> None:
        importers = {
            "trading.total_score": ("PANIC_TOTAL_CAP", "SCORE_LIMIT"),
            "trading.stock_recommender": ("PANIC_TOTAL_CAP", "LOOKBACK_DAYS", "LOW_REWARD_PENALTY", "PLAN_MAX_STOP_ATR", "PLAN_MIN_TARGET_ATR"),
            "trading.recm_total": ("PANIC_TOTAL_CAP",),
            "trading.recm_sell_scoring": ("SELL_PANIC_FLOOR", "SELL_RISK_PTS"),
            "trading.auto_buy": ("BUY_BEAR_RATIO",),
            "trading.panic_review": ("FLOW_LOOKBACK_DAYS", "PANIC_DROP_PCT"),
            "overseas.market": ("FLOW_BUY_PTS", "FLOW_SELL_PTS"),
            "overseas.chart_eval": ("LOW_REWARD_PENALTY", "PLAN_STOP_BUFFER", "PLAN_MAX_STOP_ATR", "PULLBACK_BAND_PCT"),
        }
        for name, consts in importers.items():
            mod = importlib.import_module(name)
            for const in consts:
                self.assertFalse(hasattr(mod, const), f"{name} 가 {const} 사본을 들고 있음 — reload 가 반영되지 않습니다")

    def test_panic_cap_reload_reaches_total_score(self) -> None:
        from trading import total_score

        with mock.patch.object(cl, "PARAMS_FILE", self.path):
            self.path.write_text(json.dumps({"market_analyzer": {"PANIC_TOTAL_CAP": 40}}), encoding="utf-8")
            cl.reload_params()
            self.assertEqual(total_score._panic_cap(), 40)
        cl.reload_params()
        self.assertEqual(total_score._panic_cap(), self.ma.PANIC_TOTAL_CAP)


class ParamsCommandTest(_TmpParamsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.ns = _namespace()
        cl.bind("demo", self.ns, KEYS)

    def test_show_set_reset_reload(self) -> None:
        from telegram.commands.params_cmd import handle_params

        text = handle_params("params")
        self.assertIn("[1] 전략 임계값", text)
        self.assertIn("demo", text)
        self.assertIn("LOOKBACK_DAYS = 60", handle_params("params demo"))
        reply = handle_params("setparam demo.LOOKBACK_DAYS 45")
        self.assertIn("60 -> 45", reply)
        self.assertEqual(self.ns["LOOKBACK_DAYS"], 45)
        self.assertIn("[ERR]", handle_params("setparam demo.PENALTY 3"))
        self.assertIn("LOOKBACK_DAYS", handle_params("params"))  # 기본값과 다른 키 표시
        self.assertIn("45 -> 60", handle_params("setparam reset demo"))
        self.assertIn("변경 없음", handle_params("params reload"))
        for text in (handle_params("params"), handle_params("params demo")):
            self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")

    def test_dispatch_routes(self) -> None:
        from telegram.commands.dispatch import dispatch_command

        self.assertIn("[1] 전략 임계값", dispatch_command("params"))
        self.assertIn("사용법", dispatch_command("setparam"))


if __name__ == "__main__":
    unittest.main()
