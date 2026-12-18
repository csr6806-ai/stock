"""거래정지·블랙리스트 종목은 비중·섹터·주식노출 집계에서 제외.
python -m unittest tests.test_weight_exclude_halt
"""

from __future__ import annotations

import unittest
from unittest import mock

from trading.portfolio_manager import Portfolio, Position
from utils.stock_blacklist import is_weight_excluded


class WeightExcludeTest(unittest.TestCase):
    def test_blacklist_excludes_from_equity_and_total_assets(self) -> None:
        halt = Position(
            code="020560",
            name="아시아나항공",
            qty=1000,
            avg_price=40_000,
            price=40_000,
            purchase=40_000_000,
            evaluation=40_000_000,
        )
        live = Position(
            code="005930",
            name="삼성전자",
            qty=10,
            avg_price=100_000,
            price=100_000,
            purchase=1_000_000,
            evaluation=1_000_000,
        )
        p = Portfolio(
            deposit=10_000_000,
            total_purchase=41_000_000,
            positions={"020560": halt, "005930": live},
        )
        with mock.patch(
            "trading.portfolio_manager.is_weight_excluded",
            side_effect=lambda c: str(c).lstrip("A") == "020560",
        ):
            self.assertEqual(p.equity_value, live.evaluation)
            self.assertEqual(p.total_assets, live.purchase + p.deposit)
            self.assertNotIn("020560", p.active_positions())
            self.assertIn("005930", p.active_positions())
            groups = p.sector_groups(sector_of=lambda _c: "전자")
            self.assertEqual(groups["전자"].value, live.evaluation)
            self.assertEqual(groups["전자"].codes, ["005930"])

    def test_is_weight_excluded_blacklist(self) -> None:
        with mock.patch("utils.stock_blacklist.is_blacklisted", return_value=True):
            self.assertTrue(is_weight_excluded("020560"))

    def test_is_weight_excluded_audit_halt(self) -> None:
        with (
            mock.patch("utils.stock_blacklist.is_blacklisted", return_value=False),
            mock.patch(
                "utils.stock_lookup.lookup_stock_meta",
                return_value={"audit": "거래정지"},
            ),
        ):
            self.assertTrue(is_weight_excluded("020560"))

    def test_is_weight_excluded_normal(self) -> None:
        with (
            mock.patch("utils.stock_blacklist.is_blacklisted", return_value=False),
            mock.patch(
                "utils.stock_lookup.lookup_stock_meta",
                return_value={"audit": "정상"},
            ),
        ):
            self.assertFalse(is_weight_excluded("005930"))


if __name__ == "__main__":
    unittest.main()
