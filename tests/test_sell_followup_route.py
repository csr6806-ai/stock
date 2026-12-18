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
        self.assertIn("최유리", route.note)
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
        self.assertIn("최유리", route.note)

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
        self.assertIn("모의", route.note)
        self.assertIn("최유리 불가", route.note)


class SellFollowupSettingsTest(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_sell_followup_settings

        cfg = get_sell_followup_settings()
        self.assertTrue(cfg["enabled"])
        self.assertLessEqual(cfg["timeout_sec"], 8)
        self.assertGreaterEqual(cfg["timeout_sec"], 2)
        self.assertGreaterEqual(cfg["max_steps"], 5)
        self.assertLessEqual(cfg["reconcile_min_age_sec"], 15)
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
            mock.patch("trading.sell_followup._chase_stop_reason", return_value=None),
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

    def test_halt_cancels_order_no_keep(self) -> None:
        """아시아나 등 거래정지 — 주문 유지 없이 미체결 취소."""
        from trading.sell_followup import SellFollowupJob, _run_job

        job = SellFollowupJob(
            host="https://host",
            stk_cd="020560",
            stk_nm="아시아나항공",
            ord_no="206814",
            ord_qty=216,
        )
        with (
            mock.patch(
                "utils.settings.get_sell_followup_settings",
                return_value={
                    "enabled": True,
                    "timeout_sec": 0.01,
                    "max_steps": 8,
                    "cancel_gap_sec": 0.01,
                    "reconcile_min_age_sec": 1,
                },
            ),
            mock.patch("trading.sell_followup.time.sleep"),
            mock.patch(
                "trading.sell_followup._chase_stop_reason",
                return_value="거래정지·블랙리스트",
            ),
            mock.patch("trading.sell_followup._cancel_open_sell", return_value=True) as cancel,
            mock.patch("trading.sell_followup._notify") as notify,
            mock.patch("trading.sell_followup.record_sell_followup_outcome") as outcome,
            mock.patch("utils.order_session.current_session") as cs,
        ):
            from utils.order_session import Session
            from datetime import time as _T

            cs.return_value = Session("KRX 정규장", _T(9, 0), _T(15, 20))
            _run_job(job)

        cancel.assert_called_once()
        self.assertEqual(outcome.call_args.kwargs.get("status"), "halt_cancel")
        msg = notify.call_args.args[0]
        self.assertIn("취소", msg)
        self.assertNotIn("주문 유지)", msg)


if __name__ == "__main__":
    unittest.main()
