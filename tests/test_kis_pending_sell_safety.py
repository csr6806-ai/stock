"""한투 대기 매도 동시성·만료·예외 안전.
python -m unittest tests.test_kis_pending_sell_safety
"""

from __future__ import annotations

import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from kis import kis_pending_sell as kps
from kis.kis_session import KisSessionError


def _item(code="005930", name="삼성전자", held=10, sell=3, score=42) -> kps.KisPendingSell:
    return kps.KisPendingSell(code, name, held, sell, score, f"{sell}주")


class SellQtyTest(unittest.TestCase):
    def test_non_positive_held_returns_zero(self) -> None:
        for held in (0, -5):
            for score in (0, 10, 20, 30, 49, 50, 80):
                self.assertEqual(kps._sell_qty(score, held), 0)


class PendingStateTest(unittest.TestCase):
    def setUp(self) -> None:
        kps.clear_pending()

    def tearDown(self) -> None:
        kps.clear_pending()

    def test_set_pending_copies_external_list(self) -> None:
        items = [_item()]
        kps.set_pending(items)
        items.append(_item("000660", "SK하이닉스"))
        snap = kps.pending_snapshot()
        self.assertEqual(len(snap), 1)
        self.assertEqual(snap[0].code, "005930")

    def test_ttl_expiry_hides_pending(self) -> None:
        kps.set_pending([_item()], ttl_sec=1)
        with mock.patch("kis.kis_pending_sell.time.time", return_value=time.time() + 2):
            self.assertFalse(kps.has_pending())
            self.assertEqual(kps.pending_snapshot(), [])
            with self.assertRaises(KisSessionError):
                kps.execute_pending()

    def test_empty_targets_keep_pending(self) -> None:
        kps.set_pending([_item()])
        self.assertEqual(kps.execute_pending([]), "매도 없음")
        self.assertTrue(kps.has_pending())
        self.assertEqual(len(kps.pending_snapshot()), 1)


class ExecuteSafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        kps.clear_pending()

    def tearDown(self) -> None:
        kps.clear_pending()

    def test_concurrent_execute_orders_once(self) -> None:
        kps.set_pending([_item()])
        barrier = threading.Barrier(3)
        calls = {"n": 0}
        lock = threading.Lock()

        def fake_order(code, qty):
            with lock:
                calls["n"] += 1
            return SimpleNamespace(qty=qty, order_no="1")

        errors: list[BaseException] = []

        def worker():
            try:
                barrier.wait(timeout=2)
                kps.execute_pending()
            except KisSessionError:
                pass
            except BaseException as exc:
                errors.append(exc)

        with mock.patch("kis.kis_pending_sell.order_cash_sell", side_effect=fake_order), mock.patch(
            "kis.kis_pending_sell.time.sleep"
        ):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for t in threads:
                t.start()
            barrier.wait(timeout=2)
            for t in threads:
                t.join(timeout=2)
        self.assertEqual(errors, [])
        self.assertEqual(calls["n"], 1)

    def test_per_item_exception_continues(self) -> None:
        items = [_item(), _item("000660", "SK하이닉스", sell=2)]
        seen: list[str] = []

        def fake_order(code, qty):
            seen.append(code)
            if code == "005930":
                raise TimeoutError("주문 타임아웃")
            return SimpleNamespace(qty=qty, order_no="9")

        with mock.patch("kis.kis_pending_sell.order_cash_sell", side_effect=fake_order), mock.patch(
            "kis.kis_pending_sell.time.sleep"
        ):
            text = kps.execute_pending(items)
        self.assertEqual(seen, ["005930", "000660"])
        self.assertIn("실패 - 주문 타임아웃", text)
        self.assertIn("성공 1건", text)
        self.assertIn("실패 1건", text)

    def test_zero_qty_skipped(self) -> None:
        item = _item(sell=0, held=10)
        with mock.patch("kis.kis_pending_sell.order_cash_sell") as order, mock.patch(
            "kis.kis_pending_sell.time.sleep"
        ) as slept:
            text = kps.execute_pending([item])
        order.assert_not_called()
        slept.assert_not_called()
        self.assertIn("스킵 (유효 수량 없음)", text)

    def test_sleep_skips_last_order(self) -> None:
        one = [_item()]
        three = [_item("1", "A"), _item("2", "B"), _item("3", "C")]

        def fake_order(code, qty):
            return SimpleNamespace(qty=qty, order_no=code)

        with mock.patch("kis.kis_pending_sell.order_cash_sell", side_effect=fake_order), mock.patch(
            "kis.kis_pending_sell.time.sleep"
        ) as slept:
            kps.execute_pending(one)
            self.assertEqual(slept.call_count, 0)
            slept.reset_mock()
            kps.execute_pending(three)
            self.assertEqual(slept.call_count, 2)


class DiagnosisIsolationTest(unittest.TestCase):
    def test_balance_failure_returns_report(self) -> None:
        with mock.patch("kis.kis_pending_sell.inquire_balance_all", side_effect=RuntimeError("잔고 실패")):
            text, pending = kps.run_sell_diagnosis()
        self.assertEqual(pending, [])
        self.assertIn("잔고 조회 실패", text)
        self.assertIn("[1]", text)

    def test_single_score_failure_continues(self) -> None:
        positions = {
            "005930": SimpleNamespace(code="005930", name="삼성전자", qty=10, evaluation=100),
            "000660": SimpleNamespace(code="000660", name="SK하이닉스", qty=5, evaluation=90),
            "035420": SimpleNamespace(code="035420", name="NAVER", qty=0, evaluation=80),
        }
        portfolio = SimpleNamespace(positions=positions)

        def score(code, name):
            if code == "005930":
                raise RuntimeError("일시적 응답 오류")
            return SimpleNamespace(total=42)

        with mock.patch("kis.kis_pending_sell.inquire_balance_all", return_value={}), mock.patch(
            "kis.kis_pending_sell.to_standard_portfolio", return_value=portfolio
        ), mock.patch("kis.kis_pending_sell.score_stock_kis", side_effect=score):
            text, pending = kps.run_sell_diagnosis()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].code, "000660")
        self.assertIn("분석 실패", text)
        self.assertIn("실패 1건", text)
        self.assertNotIn("NAVER", text)


if __name__ == "__main__":
    unittest.main()
