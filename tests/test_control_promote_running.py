"""후보 승인 중복은 대기와 실행 중을 함께 막는다."""

from __future__ import annotations

import unittest
from pathlib import Path

_ROUTE = Path(__file__).resolve().parent.parent / "web" / "src" / "app" / "api" / "control" / "route.ts"


class ControlPromoteRunningTest(unittest.TestCase):
    def test_promote_dup_covers_pending_and_running(self) -> None:
        source = _ROUTE.read_text(encoding="utf-8")
        self.assertIn('.in("status", ["PENDING", "RUNNING"])', source)
        self.assertIn("같은 후보 승인이 이미 대기 중이거나 실행 중입니다.", source)
        self.assertIn('.eq("status", "PENDING")', source)
        self.assertIn('.eq("status", "RUNNING")', source)
        self.assertIn(".gte(\"created_at\", since)", source)
        self.assertIn("같은 명령이 이미 대기 중이거나 실행 중입니다.", source)


if __name__ == "__main__":
    unittest.main()
