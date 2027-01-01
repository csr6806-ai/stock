"""웹 대시보드 화면 문구가 쉬운 한글로 보이는지 확인한다."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web" / "src"

VISIBLE = (
    WEB / "app" / "dashboard-client.tsx",
    WEB / "app" / "login" / "page.tsx",
    WEB / "app" / "layout.tsx",
    WEB / "components" / "quant-lab-panel.tsx",
    WEB / "components" / "signal-analytics-panel.tsx",
    WEB / "components" / "us-sector-heatmap.tsx",
    WEB / "components" / "control-tower-panel.tsx",
)


class WebKoreanLabelsTest(unittest.TestCase):
    def test_visible_english_labels_are_gone(self) -> None:
        blob = "\n".join(path.read_text(encoding="utf-8") for path in VISIBLE)
        for token in (
            "PnL",
            "R:R",
            "JSON 다운로드",
            "SCHEDULE 이벤트",
            "관련 SCHEDULE",
            "refresh failed",
            "MDD %",
            "MDD 비율",
            "OOS EV",
            "ai-stock",
            "followup",
            "VWAP",
            ">EV<",
            ">CSV<",
            "MEM ",
            "GICS",
            "URL 복사",
            "퀀트 랩",
            "포지션",
        ):
            self.assertNotIn(token, blob, token)

    def test_korean_replacements_are_present(self) -> None:
        dash = (WEB / "app" / "dashboard-client.tsx").read_text(encoding="utf-8")
        quant = (WEB / "components" / "quant-lab-panel.tsx").read_text(encoding="utf-8")
        signals = (WEB / "components" / "signal-analytics-panel.tsx").read_text(encoding="utf-8")
        self.assertIn("주식 대시보드", dash)
        self.assertIn("손익률", dash)
        self.assertIn("기록 파일 받기", dash)
        self.assertIn("전략 검증", dash)
        self.assertIn("기대수익", quant)
        self.assertIn("손익비", quant)
        self.assertIn("최대낙폭 %", quant)
        self.assertIn("기대수익", signals)
        self.assertIn("손익비", signals)


if __name__ == "__main__":
    unittest.main()
