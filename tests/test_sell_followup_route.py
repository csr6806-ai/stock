"""매도 미체결 재주문 경로 — SOR + 최유리 / 정규장 시장가 SOR.
python -m unittest tests.test_sell_followup_route
"""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest import mock

from utils.order_session import resolve_order_route


class SellOrderRouteTest(unittest.TestCase):
    def test_regular_market_sell_uses_best_and_sor_on_real(self) -> None:
        with (
            mock.patch("utils.order_session.is_mock", return_value=False),
            mock.patch("utils.order_session.current_session") as cs,
        ):
            from utils.order_session import Session
            from datetime import time as _T

            cs.return_value = Session("KRX 정규장", _T(9, 0), _T(15, 20))
            route = resolve_order_route("https://api.kiwoom.com", "020560", "sell", None)
        self.assertEqual(route.stex, "SOR")
        self.assertEqual(route.trde_tp, "6")
        self.assertEqual(route.note, "")
        self.assertFalse(route.blocked)

    def test_fill_priority_sell_uses_best_bid_type(self) -> None:
        with (
            mock.patch("utils.order_session.is_mock", return_value=False),
            mock.patch("utils.order_session.current_session") as cs,
        ):
            from utils.order_session import Session
            from datetime import time as _T

            cs.return_value = Session("KRX 정규장", _T(9, 0), _T(15, 20))
            route = resolve_order_route(
                "https://api.kiwoom.com", "020560", "sell", None, fill_priority=True
            )
        self.assertEqual(route.stex, "SOR")
        self.assertEqual(route.trde_tp, "6")
        self.assertEqual(route.note, "")

    def test_mock_keeps_krx_market_not_best(self) -> None:
        """모의는 RC4026으로 최유리 불가 → 시장가(3) + KRX."""
        with (
            mock.patch("utils.order_session.is_mock", return_value=True),
            mock.patch("utils.order_session.current_session") as cs,
        ):
            from utils.order_session import Session
            from datetime import time as _T

            cs.return_value = Session("KRX 정규장", _T(9, 0), _T(15, 20))
            route = resolve_order_route("https://mockapi.kiwoom.com", "020560", "sell", None)
        self.assertEqual(route.stex, "KRX")
        self.assertEqual(route.trde_tp, "3")
        self.assertEqual(route.note, "")


class SellFollowupSettingsTest(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_sell_followup_settings

        cfg = get_sell_followup_settings()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["timeout_sec"], 30)
        self.assertGreaterEqual(cfg["max_steps"], 5)
        self.assertEqual(cfg["reconcile_min_age_sec"], 30)
        self.assertIn("cancel_gap_sec", cfg)


class SellFollowupNoExhaustTest(unittest.TestCase):
    def test_continues_past_soft_steps_until_filled(self) -> None:
        """max_steps 를 넘겨도 한도 초과로 끝내지 않고 체결까지 재추격."""
        from trading.sell_followup import SellFollowupJob, _run_job

        job = SellFollowupJob(
            host="https://host",
            stk_cd="362320",
            stk_nm="청담글로벌",
            ord_no="1",
            ord_qty=10,
            strategy="test",
        )
        oso_live = [{"ord_no": "1", "stk_cd": "362320", "oso_qty": "10", "stex_tp": "1"}]
        calls = {"n": 0}

        def fake_oso(_host: str):
            calls["n"] += 1
            if calls["n"] >= 3:
                return []  # 체결·소멸
            return list(oso_live)

        with (
            mock.patch(
                "utils.settings.get_sell_followup_settings",
                return_value={
                    "enabled": True,
                    "timeout_sec": 0.01,
                    "max_steps": 1,
                    "cancel_gap_sec": 0.01,
                    "reconcile_min_age_sec": 1,
                },
            ),
            mock.patch("trading.sell_followup.time.sleep"),
            mock.patch("trading.sell_followup._fetch_oso", side_effect=fake_oso),
            mock.patch("trading.sell_followup._cancel", return_value=True),
            mock.patch("trading.sell_followup._place_aggressive_sell", return_value="2"),
            mock.patch("trading.sell_followup._notify"),
            mock.patch("trading.sell_followup.record_sell_followup_outcome") as outcome,
            mock.patch("utils.order_session.current_session") as cs,
        ):
            from utils.order_session import Session
            from datetime import time as _T

            cs.return_value = Session("KRX 정규장", _T(9, 0), _T(15, 20))
            _run_job(job)

        statuses = [c.kwargs.get("status") for c in outcome.call_args_list]
        self.assertNotIn("exhausted", statuses)
        self.assertIn("filled", statuses)

    def test_query_failure_keeps_watching(self) -> None:
        from trading.sell_followup import SellFollowupJob, _run_job

        job = SellFollowupJob(host="https://host", stk_cd="005930", stk_nm="삼성전자", ord_no="1", ord_qty=2)
        calls = {"n": 0}

        def fake_oso(_host: str):
            calls["n"] += 1
            if calls["n"] == 1:
                return None
            return []

        with (
            mock.patch(
                "utils.settings.get_sell_followup_settings",
                return_value={
                    "enabled": True,
                    "timeout_sec": 0.01,
                    "max_steps": 1,
                    "cancel_gap_sec": 0.01,
                    "reconcile_min_age_sec": 1,
                },
            ),
            mock.patch("trading.sell_followup.time.sleep"),
            mock.patch("trading.sell_followup._fetch_oso", side_effect=fake_oso),
            mock.patch("trading.sell_followup._notify"),
            mock.patch("trading.sell_followup.record_sell_followup_outcome") as outcome,
            mock.patch("utils.order_session.current_session") as cs,
        ):
            from utils.order_session import Session
            from datetime import time as _T

            cs.return_value = Session("KRX 정규장", _T(9, 0), _T(15, 20))
            _run_job(job)

        self.assertGreaterEqual(calls["n"], 2)
        statuses = [c.kwargs.get("status") for c in outcome.call_args_list]
        self.assertEqual(statuses, ["filled"])

    def test_a_prefix_matches_open_sell(self) -> None:
        from trading.sell_followup import _fetch_oso, _find_row, _norm_stk

        self.assertEqual(_norm_stk("A005930"), "005930")
        self.assertEqual(_norm_stk("005930"), "005930")
        row = _find_row(
            [{"ord_no": "00012", "stk_cd": "A005930", "oso_qty": "3"}],
            "12",
            "005930",
        )
        self.assertIsNotNone(row)
        with mock.patch("api.ka10075.fn_ka10075", side_effect=RuntimeError("down")):
            self.assertIsNone(_fetch_oso("https://host"))
        with mock.patch(
            "api.ka10075.fn_ka10075",
            return_value={"return_code": 1, "return_msg": "조회 실패", "oso": []},
        ):
            self.assertIsNone(_fetch_oso("https://host"))


if __name__ == "__main__":
    unittest.main()
