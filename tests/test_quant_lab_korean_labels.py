"""퀀트 랩 화면은 드리프트 태그와 설정 키를 한글로 보여 준다."""

from __future__ import annotations

import unittest
from pathlib import Path

_PANEL = Path(__file__).resolve().parent.parent / "web" / "src" / "components" / "quant-lab-panel.tsx"


class QuantLabKoreanLabelTest(unittest.TestCase):
    def test_panel_maps_tags_and_params_to_korean(self) -> None:
        source = _PANEL.read_text(encoding="utf-8")
        self.assertIn('EVENT_TAILWIND_BUY: "이벤트 순풍 매수"', source)
        self.assertIn('us_sector_weight_morning: "오전 미국 섹터 비중"', source)
        self.assertIn("tagLabel(row.tag)", source)
        self.assertIn("paramLabel(key)", source)
        self.assertIn('"기타 신호"', source)
        self.assertIn('"기타 설정"', source)
        self.assertNotIn("`${row.tag || \"-\"}`", source)
        self.assertNotIn("`${key} ${value}`", source)
        self.assertIn("candidateLabel(row.candidate_id)", source)
        self.assertIn("`후보 ${Number(match[1])}`", source)
        self.assertNotIn("<td>{row.candidate_id}</td>", source)
        self.assertNotIn("<strong>{row.candidate_id}</strong>", source)


if __name__ == "__main__":
    unittest.main()
