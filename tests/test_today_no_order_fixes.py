"""오늘 미주문 원인 수정. python -m unittest tests.test_today_no_order_fixes"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from trading.external_account import Holding, PositionEval
from trading.portfolio_risk import _positions_from_hantu, _positions_from_samsung, _resolve_host


class HostAndMarkTest(unittest.TestCase):
    def test_resolve_host_uses_login_session(self) -> None:
        with mock.patch("utils.session.get_host_url", return_value="https://mockapi.kiwoom.com"):
            self.assertEqual(_resolve_host(), "https://mockapi.kiwoom.com")

    def test_hantu_uses_market_value_not_cost(self) -> None:
        holding = Holding("005930", "삼성전자", 10, 70_000)
        quoted = PositionEval(holding, price=50_000)

        class _Pf:
            positions = [quoted]

        manager = mock.Mock()
        manager.find.return_value = "한투"
        manager.holdings.return_value = [holding]
        with mock.patch("trading.external_account.manager", manager):
            with mock.patch(
                "trading.external_account.calculate_external_portfolio", return_value=_Pf()
            ):
                rows = _positions_from_hantu(lambda _code: "전기/전자", "https://mockapi.kiwoom.com")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].eval_amount, 500_000)

    def test_hantu_falls_back_to_cost_when_quote_fails(self) -> None:
        holding = Holding("005930", "삼성전자", 10, 70_000)
        manager = mock.Mock()
        manager.find.return_value = "한투"
        manager.holdings.return_value = [holding]
        with mock.patch("trading.external_account.manager", manager):
            with mock.patch(
                "trading.external_account.calculate_external_portfolio",
                side_effect=RuntimeError("quote down"),
            ):
                rows = _positions_from_hantu(lambda _code: "전기/전자", "https://mockapi.kiwoom.com")
        self.assertEqual(rows[0].eval_amount, 700_000)

    def test_samsung_uses_market_value_when_host_set(self) -> None:
        holding = Holding("000660", "SK하이닉스", 2, 200_000)
        quoted = PositionEval(holding, price=150_000)

        class _Pf:
            positions = [quoted]

        manager = mock.Mock()
        manager.find.return_value = "삼증"
        manager.holdings.return_value = [holding]
        with mock.patch("trading.external_account.manager", manager):
            with mock.patch(
                "trading.external_account.calculate_external_portfolio", return_value=_Pf()
            ):
                rows = _positions_from_samsung(lambda _code: "전기/전자", "https://mockapi.kiwoom.com")
        self.assertEqual(rows[0].eval_amount, 300_000)


class ViRequestTest(unittest.TestCase):
    def test_ka10054_sends_required_zero_fields(self) -> None:
        from api import ka10054

        captured = {}

        def _post(*_args, **kwargs):
            captured.update(kwargs.get("body") or {})
            return {"return_code": 0, "motn_stk": []}, {}

        with mock.patch.object(ka10054, "get_token", return_value="token"):
            with mock.patch.object(ka10054, "get_trading_mode", return_value="paper"):
                with mock.patch.object(ka10054, "post_api", side_effect=_post):
                    ka10054.fn_ka10054("https://mockapi.kiwoom.com", "005930")
        self.assertEqual(captured.get("min_trde_qty"), "0")
        self.assertEqual(captured.get("max_trde_qty"), "0")
        self.assertEqual(captured.get("min_trde_prica"), "0")
        self.assertEqual(captured.get("max_trde_prica"), "0")


class ScheduleAlignTest(unittest.TestCase):
    def test_previous_0900_default_migrates_to_0910(self) -> None:
        from utils import settings as st

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
            default = root / "settings-default.json"
            settings = root / "settings.json"
            shutil.copy(src, default)
            raw = json.loads(default.read_text(encoding="utf-8"))
            raw["auto_buy_schedule"]["schedule"] = list(st._PREV_DEFAULT_AUTO_BUY_SCHEDULE_30M)
            settings.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            with mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings):
                cfg = st.get_auto_buy_schedule()
            self.assertEqual(cfg["schedule"][0], "09:10")
            self.assertNotIn("09:00", cfg["schedule"])
            saved = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(saved["auto_buy_schedule"]["schedule"][0], "09:10")

    def test_scheduled_buy_waits_until_entry_start(self) -> None:
        from telegram import exit_scheduler as sched

        waits: list[float] = []

        class _Stop:
            def is_set(self) -> bool:
                return False

            def wait(self, seconds: float) -> bool:
                waits.append(seconds)
                return False

        frozen = datetime(2026, 12, 21, 9, 0, 0)
        with mock.patch.object(sched, "_stop_event", _Stop()):
            with mock.patch.object(sched, "datetime") as dt:
                dt.now.return_value = frozen
                dt.side_effect = lambda *a, **k: datetime(*a, **k)
                with mock.patch("utils.settings.get_entry_guard", return_value={"start": "09:10"}):
                    sched._wait_until_entry_start("09:00")
        self.assertEqual(len(waits), 1)
        self.assertAlmostEqual(waits[0], 600.0, delta=1.0)


if __name__ == "__main__":
    unittest.main()
