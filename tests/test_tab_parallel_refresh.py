"""섹터·신호·퀀트 탭 조회는 다른 대시보드 조회와 같이 시작한다."""

from __future__ import annotations

import unittest
from pathlib import Path

_CLIENT = Path(__file__).resolve().parent.parent / "web" / "src" / "app" / "dashboard-client.tsx"


class TabParallelRefreshTest(unittest.TestCase):
    def test_extra_tabs_join_main_refresh(self) -> None:
        source = _CLIENT.read_text(encoding="utf-8")
        start = source.index("const [oRes, pRes, eRes, aRes, rRes, cRes, sRes, gRes, qRes] = await Promise.all([")
        end = source.index("]);", start)
        block = source[start:end]
        self.assertIn('tab === "sectors"', block)
        self.assertIn('tab === "signals"', block)
        self.assertIn('tab === "quant"', block)
        self.assertIn('tab === "control" ? pullControl()', block)
        after = source[end:]
        self.assertNotIn('const sRes = await pull("/api/us-sectors")', after)
        self.assertNotIn('const gRes = await pull("/api/signal-analytics")', after)
        self.assertNotIn('const qRes = await pull("/api/quant-lab")', after)
        self.assertIn('pullExtra("/api/us-sectors")', source)
        self.assertIn('pullExtra("/api/signal-analytics")', source)
        self.assertIn('pullExtra("/api/quant-lab")', source)


if __name__ == "__main__":
    unittest.main()
