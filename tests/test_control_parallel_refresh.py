"""제어 탭은 명령 목록을 다른 대시보드 조회와 같이 불러온다."""

from __future__ import annotations

import unittest
from pathlib import Path

_CLIENT = Path(__file__).resolve().parent.parent / "web" / "src" / "app" / "dashboard-client.tsx"


class ControlParallelRefreshTest(unittest.TestCase):
    def test_control_fetch_joins_main_refresh(self) -> None:
        source = _CLIENT.read_text(encoding="utf-8")
        start = source.index("const [oRes, pRes, eRes, aRes, rRes, cRes, sRes, gRes, qRes] = await Promise.all([")
        end = source.index("]);", start)
        block = source[start:end]
        self.assertIn('tab === "control" ? pullControl()', block)
        after = source[end:]
        self.assertNotIn('if (tab === "control") {\n        const headers', after)
        self.assertIn('tab === "control") {\n          const cRes = await pullExtra("/api/control");', source)


if __name__ == "__main__":
    unittest.main()
