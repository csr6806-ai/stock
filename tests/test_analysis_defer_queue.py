"""분석 락 busy 시 스케줄 job 대기열 → 종료 후 handoff.
python -m unittest tests.test_analysis_defer_queue
"""

from __future__ import annotations

import threading
import time
import unittest

from telegram import analysis_gate as gate


class AnalysisDeferQueueTest(unittest.TestCase):
    def setUp(self) -> None:
        gate.clear_pending_analysis()
        gate.set_notify(lambda _msg: None)
        if gate.analysis_lock.locked():
            gate.analysis_lock.release()
        gate.clear_pending_analysis()

    def tearDown(self) -> None:
        gate.clear_pending_analysis()
        deadline = time.time() + 2.0
        while gate.analysis_lock.locked() and time.time() < deadline:
            time.sleep(0.01)
        if gate.analysis_lock.locked():
            gate.analysis_lock.release()
        gate.clear_pending_analysis()
        gate.set_notify(None)

    def test_busy_without_defer_returns_message(self) -> None:
        hold = threading.Event()
        release = threading.Event()
        done = threading.Event()

        def first() -> None:
            hold.set()
            release.wait(timeout=2)
            done.set()

        self.assertIsNone(gate.start_analysis("first", first))
        self.assertTrue(hold.wait(timeout=2))
        busy = gate.start_analysis("second", lambda: None)
        self.assertEqual(busy, gate.BUSY_MESSAGE)
        self.assertEqual(gate.pending_analysis_names(), [])
        release.set()
        self.assertTrue(done.wait(timeout=2))

    def test_defer_queues_and_runs_after_release(self) -> None:
        order: list[str] = []
        first_hold = threading.Event()
        first_release = threading.Event()
        second_done = threading.Event()
        notices: list[str] = []
        gate.set_notify(notices.append)

        def first() -> None:
            order.append("first")
            first_hold.set()
            first_release.wait(timeout=2)

        def second() -> None:
            order.append("second")
            second_done.set()

        self.assertIsNone(gate.start_analysis("first", first))
        self.assertTrue(first_hold.wait(timeout=2))
        msg = gate.start_analysis("autobuy", second, defer_if_busy=True)
        self.assertIsNotNone(msg)
        self.assertIn("대기열", msg or "")
        self.assertEqual(gate.pending_analysis_names(), ["autobuy"])
        first_release.set()
        self.assertTrue(second_done.wait(timeout=2))
        self.assertEqual(order, ["first", "second"])
        self.assertEqual(gate.pending_analysis_names(), [])
        self.assertTrue(any("autobuy" in n and "이어서" in n for n in notices))

    def test_same_name_replaces_pending(self) -> None:
        hold = threading.Event()
        release = threading.Event()
        ran: list[str] = []

        def first() -> None:
            hold.set()
            release.wait(timeout=2)

        def job_a() -> None:
            ran.append("a")

        def job_b() -> None:
            ran.append("b")

        self.assertIsNone(gate.start_analysis("holder", first))
        self.assertTrue(hold.wait(timeout=2))
        gate.start_analysis("autobuy", job_a, defer_if_busy=True)
        gate.start_analysis("autobuy", job_b, defer_if_busy=True)
        self.assertEqual(gate.pending_analysis_names(), ["autobuy"])
        release.set()
        deadline = time.time() + 2.0
        while time.time() < deadline and "b" not in ran:
            time.sleep(0.01)
        self.assertEqual(ran, ["b"])


if __name__ == "__main__":
    unittest.main()
