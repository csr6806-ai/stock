"""dev_prompt_queue 단위 테스트."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from utils import dev_prompt_queue as q


class DevPromptQueueTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dir = self.root / "dev_prompts"
        self.dir.mkdir()
        self.state = self.root / "logs" / "changes" / "dev_prompt_queue.json"
        self.state.parent.mkdir(parents=True)
        self.patches = [
            mock.patch.object(q, "_ROOT", self.root),
            mock.patch.object(q, "_DIR", self.dir),
            mock.patch.object(q, "_STATE", self.state),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _touch(self, name: str, body: str = "# x\n") -> None:
        (self.dir / name).write_text(body, encoding="utf-8")

    def test_baseline_then_only_new_is_pending(self) -> None:
        self._touch("20261210_1000_old.md")
        self._touch("20261211_1000_old2.md")
        q.baseline()
        self.assertEqual(q.pending_files(), [])
        self._touch("20261214_1500_new.md")
        pending = q.pending_files()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["file"], "20261214_1500_new.md")

    def test_date_order(self) -> None:
        q.baseline()
        self._touch("20261215_1200_b.md")
        self._touch("20261214_0900_a.md")
        self._touch("20261215_0800_c.md")
        names = [p["file"] for p in q.pending_files()]
        self.assertEqual(
            names,
            ["20261214_0900_a.md", "20261215_0800_c.md", "20261215_1200_b.md"],
        )

    def test_done_removes_from_pending(self) -> None:
        q.baseline()
        self._touch("20261214_1213_x.md")
        self.assertEqual(len(q.pending_files()), 1)
        q.mark("20261214_1213_x.md", "done", changelog_id=1)
        self.assertEqual(q.pending_files(), [])

    def test_ignores_gdoc(self) -> None:
        q.baseline()
        (self.dir / "20261214_1213_x.md.gdoc").write_text("{}", encoding="utf-8")
        self.assertEqual(q.pending_files(), [])

    def test_session_context_lists_pending(self) -> None:
        q.baseline()
        self._touch("20261214_1213_x.md")
        text = q.session_context()
        self.assertIn("20261214_1213_x.md", text)
        self.assertIn("대기", text)


if __name__ == "__main__":
    unittest.main()
