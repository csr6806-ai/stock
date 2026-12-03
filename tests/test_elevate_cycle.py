"""고도화 15분 사이클 상태·패치 검증."""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from utils import elevate_history as eh
from utils import elevate_state as st
from utils.safe_patch import apply_search_replace, validate_path


class ElevateStateTest(unittest.TestCase):
    def test_slot_key_aligns_15(self) -> None:
        t = datetime(2026, 12, 2, 10, 17, 30)
        self.assertEqual(st.slot_key(t, 15), "2026-12-02 10:15")
        t2 = datetime(2026, 12, 2, 10, 0, 0)
        self.assertEqual(st.slot_key(t2, 15), "2026-12-02 10:00")

    def test_lane_flip(self) -> None:
        self.assertEqual(st.next_lane_flip({"next_lane": "system"}), "trading")
        self.assertEqual(st.next_lane_flip({"next_lane": "trading"}), "system")

    def test_advance_lane_mode_trading(self) -> None:
        self.assertEqual(st.advance_next_lane("trading", {"next_lane": "system"}), "trading")

    def test_expire_stale_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "elevate_cycle_state.json"
            with mock.patch.object(st, "STATE_PATH", path):
                st.set_pending(
                    lane="trading",
                    slot="2026-12-02 13:00",
                    title="old",
                    summary="s",
                    outline="o",
                )
                # created_at is now — not stale
                self.assertIsNone(st.expire_stale_pending(max_age_min=30))
                self.assertIsNotNone(st.get_pending())
                # force old created_at
                state = st.load_state()
                state["pending"]["created_at"] = "2026-12-02T12:00:00"
                st.save_state(state)
                expired = st.expire_stale_pending(
                    max_age_min=30,
                    now=datetime(2026, 12, 2, 13, 0, 0),
                )
                self.assertIsNotNone(expired)
                self.assertIsNone(st.get_pending())

    def test_pending_roundtrip(self, ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "elevate_cycle_state.json"
            with mock.patch.object(st, "STATE_PATH", path):
                p = st.set_pending(
                    lane="system",
                    slot="2026-12-02 10:15",
                    title="t",
                    summary="s",
                    outline="o",
                )
                self.assertIsNotNone(st.get_pending())
                self.assertEqual(p["title"], "t")
                st.clear_pending()
                self.assertIsNone(st.get_pending())


class ElevateHistoryTest(unittest.TestCase):
    def test_similarity_and_duplicate(self) -> None:
        self.assertGreater(
            eh.similarity("주포 평단가 동적 청산", "주포 평단가 및 수급 점수 기반 동적 청산"),
            0.3,
        )
        hist = {
            "elevate_implementations": [
                {"source": "elevate_implement", "title": "주포 평단가 및 수급 점수 기반 동적 청산 로직 고도화", "summary": "청산"},
            ],
            "elevate_proposals": [],
            "daily_briefing_topics": [],
            "recent_code_changes": [{"source": "changelog", "title": "고도화 간격 10분", "summary": ""}],
        }
        hit = eh.find_duplicate("주포 평단가 동적 청산 로직", "청산", history=hist, threshold=0.35)
        self.assertIsNotNone(hit)
        miss = eh.find_duplicate("완전히 다른 MDD 복기 섹션", "보유 MDD", history=hist, threshold=0.45)
        self.assertIsNone(miss)

    def test_record_proposal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "elevate_proposals.jsonl"
            with mock.patch.object(eh, "PROPOSAL_PATH", path):
                eh.record_proposal(lane="trading", title="t1", summary="s1", status="proposed")
                rows = eh.load_elevate_proposals(days=30)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["title"], "t1")


class SafePatchTest(unittest.TestCase):
    def test_validate_path(self) -> None:
        self.assertEqual(validate_path("trading/foo.py"), "trading/foo.py")
        self.assertIsNone(validate_path("config/config.py"))
        self.assertIsNone(validate_path("../evil.py"))

    def test_search_replace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "utils/foo.py"
            p = root / rel
            p.parent.mkdir(parents=True)
            p.write_text("hello\nworld\n", encoding="utf-8")
            with mock.patch("utils.safe_patch._ROOT", root):
                ok, msg = apply_search_replace(rel, "hello", "hi")
                self.assertTrue(ok)
                self.assertEqual(p.read_text(encoding="utf-8"), "hi\nworld\n")


if __name__ == "__main__":
    unittest.main()