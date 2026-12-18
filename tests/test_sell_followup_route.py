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


if __name__ == "__main__":
    unittest.main()
