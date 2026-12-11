"""2·3차 분할 매수 target_budget 하향 재클램프."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading.fractional_manager import (
    MAX_STEP,
    FractionalOrderManager,
    clamp_followup_target,
    tranche_amount,
)
from utils import settings as st


class ClampFollowupTargetTest(unittest.TestCase):
    def test_first_step_uses_fresh_cap(self) -> None:
        target, tranche, prev = clamp_followup_target(0, 0, 900_000)
        self.assertEqual(target, 900_000)
        self.assertEqual(tranche, tranche_amount(900_000, 0))
        self.assertEqual(prev, 0)

    def test_no_down_when_cap_above_stored(self) -> None:
        target, tranche, prev = clamp_followup_target(900_000, 1, 1_200_000)
        self.assertEqual(target, 900_000)
        self.assertEqual(tranche, tranche_amount(900_000, 1))
        self.assertEqual(prev, 900_000)
        # 상향 금지: fresh_cap 이 커도 타겟은 900만 유지
        self.assertEqual(tranche, 300_000)

    def test_down_clamp_reduces_followup_tranche(self) -> None:
        # 1차 때 900만 확정·300만 집행(step=1) 후 여력 600만으로 하락
        target, tranche, prev = clamp_followup_target(900_000, 1, 600_000)
        self.assertEqual(prev, 900_000)
        self.assertEqual(target, 600_000)
        # already=300만, desired_cum=400만 → 이번 100만
        self.assertEqual(tranche, 100_000)

    def test_down_clamp_no_room_left(self) -> None:
        # 여력이 이미 집행분 이하
        target, tranche, prev = clamp_followup_target(900_000, 1, 250_000)
        self.assertEqual(target, 250_000)
        self.assertEqual(prev, 900_000)
        self.assertEqual(tranche, 0)

    def test_step2_after_persist(self) -> None:
        # 타겟이 600만으로 저장된 뒤 step=2
        target, tranche, prev = clamp_followup_target(600_000, 2, 600_000)
        self.assertEqual(target, 600_000)
        self.assertEqual(tranche, tranche_amount(600_000, 2))
        self.assertEqual(tranche, 200_000)


class FractionalPersistTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "fractional_state.json"
        self.mgr = FractionalOrderManager(self.path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_set_target_budget_down_only(self) -> None:
        self.mgr.register_buy("005930", "삼성전자", "1", 10, to_step=1, target_budget=900_000, held_before=0)
        # 체결 반영 흉내: buy_step 직접 저장
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["005930"]["buy_step"] = 1
        data["005930"]["pending"] = []
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        self.assertEqual(self.mgr.set_target_budget("005930", 600_000, down_only=True), 600_000)
        self.assertEqual(self.mgr.get("005930").target_budget, 600_000)
        # 상향 시도 무시
        self.assertEqual(self.mgr.set_target_budget("005930", 800_000, down_only=True), 600_000)
        self.assertEqual(self.mgr.get("005930").target_budget, 600_000)

    def test_register_buy_accepts_lower_target(self) -> None:
        self.mgr.register_buy("005930", "삼성전자", "1", 10, to_step=1, target_budget=900_000, held_before=0)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["005930"]["buy_step"] = 1
        data["005930"]["pending"] = []
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.mgr.register_buy("005930", "삼성전자", "2", 5, to_step=2, target_budget=600_000, held_before=10)
        self.assertEqual(self.mgr.get("005930").target_budget, 600_000)


class SettingsFallbackTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
        default = root / "settings-default.json"
        settings = root / "settings.json"
        shutil.copy(src, default)
        data = json.loads(default.read_text(encoding="utf-8"))
        data.get("auto_buy", {}).pop("target_budget_reclamp", None)
        def_data = json.loads(default.read_text(encoding="utf-8"))
        def_data.get("auto_buy", {}).pop("target_budget_reclamp", None)
        default.write_text(json.dumps(def_data, ensure_ascii=False), encoding="utf-8")
        settings.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self._st = mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings)
        self._st.start()

    def tearDown(self) -> None:
        self._st.stop()
        self._tmp.cleanup()

    def test_missing_key_defaults_true(self) -> None:
        self.assertTrue(st.get_auto_buy_settings()["target_budget_reclamp"])


if __name__ == "__main__":
    unittest.main()
