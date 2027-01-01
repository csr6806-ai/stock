"""웹 미국 섹터 스냅샷이 엑셀 시트와 종목 매칭을 담는지 확인한다."""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from overseas.sector_map import heatmap_snapshot, load_sector_mapping, load_sector_workbook_meta


def _write_workbook(path: Path, *, sheets: set[str], mismatch: bool = False, nan_return: bool = False) -> None:
    wb = Workbook()
    first = True

    def add(name: str):
        nonlocal first
        if first:
            ws = wb.active
            ws.title = name
            first = False
            return ws
        return wb.create_sheet(name)

    if "Summary" in sheets:
        ws = add("Summary")
        ws["A4"] = "전체 세분화 섹터 수"
        ws["C4"] = "연관성 [상] 핵심 섹터"
        ws["E4"] = "오전 추천 US 가중치(기본)"
        ws["G4"] = "익일 추천 US 가중치(기본)"
        ws["A5"] = 1
        ws["C5"] = 1
        ws["E5"] = 0.55
        ws["G5"] = 0.5
        ws["A10"] = "GICS 대분류"
        ws["B10"] = "세분화 수"
        ws["C10"] = "연관성 [상]"
        ws["A11"] = "정보기술 (IT)"
        ws["B11"] = 1
        ws["C11"] = 1

    if "US_KR_Sector_Mapping" in sheets:
        ws = add("US_KR_Sector_Mapping")
        headers = [
            "GICS 대분류",
            "세분화 섹터",
            "섹터코드",
            "미국 대표 ETF",
            "미국 대표 종목(티커)",
            "한국 매칭 대표주",
            "한국 종목코드",
            "한국 매칭 ETF",
            "연관성",
            "연동 사용",
            "US 등락률(%) [API연동]",
            "US 섹터점수 [Auto]",
            "선정 근거 / 메모",
        ]
        for idx, name in enumerate(headers, 1):
            ws.cell(4, idx, name)
        names = "SK하이닉스, 한미반도체, 이수페타시스" if mismatch else "SK하이닉스, 한미반도체"
        codes = "000660, 042700" 
        ws.append([])  # keep row 5 empty? append goes to next empty which may be row 1
        # write explicitly on row 5
        values = [
            "정보기술 (IT)",
            "AI 반도체 · GPU",
            "IT_AI_GPU",
            "SMH, SOXX",
            "NVDA, AMD",
            names,
            codes,
            "TIGER 미국필라델피아반도체나스닥",
            "상",
            "Y",
            float("nan") if nan_return else None,
            float("inf") if nan_return else None,
            "AI 가속기",
        ]
        for idx, value in enumerate(values, 1):
            ws.cell(5, idx, value)

    if "Config_Weights" in sheets:
        ws = add("Config_Weights")
        ws["A4"] = "[1] 추천 모드별 가중치 배분"
        ws["A5"] = "추천 모드"
        ws["B5"] = "설정 키(nextday_pick)"
        ws["C5"] = "US 섹터 가중치"
        ws["D5"] = "국내 점수 가중치"
        ws["E5"] = "합계 [Auto]"
        ws["F5"] = "50%↑ 충족"
        ws["G5"] = "설명"
        ws["A6"] = "오전 매수 후보 (09:30)"
        ws["B6"] = "us_sector_weight_morning"
        ws["C6"] = 0.55
        ws["D6"] = 0.45
        ws["E6"] = 1
        ws["F6"] = "OK"
        ws["G6"] = "직전 미국장 반영"

    if "How_To_Use" in sheets:
        ws = add("How_To_Use")
        ws["A4"] = "단계"
        ws["B4"] = "구분"
        ws["C4"] = "상세 내용"
        ws["D4"] = "비고"
        ws["A5"] = "1단계"
        ws["B5"] = "엑셀 파일 배치"
        ws["C5"] = "파일을 복사합니다."
        ws["D5"] = "이 파일만 편집"

    if first:
        wb.active.title = "US_KR_Sector_Mapping"
    wb.save(path)
    wb.close()


class SectorMapWebPayloadTest(unittest.TestCase):
    def test_full_workbook_payload(self) -> None:
        snap = heatmap_snapshot()
        json.dumps(snap, allow_nan=False, ensure_ascii=False)
        self.assertGreaterEqual(len(snap["sectors"]), 36)
        self.assertTrue(snap["mapping_loaded"])
        self.assertEqual(snap["source_file"], "config/data/us_kr_sector_mapping.xlsx")
        self.assertTrue(snap["updated_at"])
        row = next(item for item in snap["sectors"] if item["sector_code"] == "IT_AI_GPU")
        self.assertIn("NVDA", row["us_tickers"])
        self.assertEqual(row["us_names"][row["us_tickers"].index("NVDA")], "엔비디아")
        self.assertEqual(row["us_etf_names"][row["us_etfs"].index("SMH")], "반에크 반도체 ETF")
        self.assertIn("SK하이닉스", row["kr_names"])
        self.assertTrue(row["kr_etfs"])
        self.assertTrue(row["enabled"])
        self.assertTrue(row["memo"])
        self.assertEqual(len(row["kr_pairs"]), max(len(row["kr_names"]), len(row["kr_codes"])))
        summary = snap["summary"]
        self.assertEqual(summary["total_sectors"], 36)
        self.assertEqual(summary["high_corr_sectors"], 17)
        self.assertGreaterEqual(summary["gics_count"], 11)
        self.assertIsNotNone(summary["morning_us_weight"])
        self.assertIsNotNone(summary["nextday_us_weight"])
        self.assertTrue(summary["gics_breakdown"])
        self.assertTrue(snap["config_weights"])
        morning = next(item for item in snap["config_weights"] if item.get("setting_key") == "us_sector_weight_morning")
        self.assertEqual(morning["excel_value"], 0.55)
        self.assertIsNotNone(morning["runtime_value"])
        self.assertTrue(morning["meets_half"])
        self.assertGreaterEqual(len(snap["how_to_use"]), 5)
        self.assertEqual(snap["how_to_use"][0]["step"], "1단계")
        unnamed = [
            ticker
            for item in snap["sectors"]
            for ticker, name in zip(item["us_tickers"], item["us_names"])
            if not name
        ]
        self.assertEqual(sorted(set(unnamed)), ["ABB", "CTLT(참고)"])

        platform = next(item for item in snap["sectors"] if item["sector_code"] == "COMM_PLATFORM")
        self.assertEqual(len(platform["kr_pairs"]), max(len(platform["kr_names"]), len(platform["kr_codes"])))
        self.assertGreater(len(platform["kr_names"]), len(platform["kr_codes"]))

    def test_missing_sheets_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map.xlsx"
            _write_workbook(path, sheets={"US_KR_Sector_Mapping"})
            snap = heatmap_snapshot(map_path=str(path), cache_path=str(Path(tmp) / "missing-cache.json"))
            json.dumps(snap, allow_nan=False)
            self.assertEqual(len(snap["sectors"]), 1)
            self.assertEqual(snap["sectors"][0]["us_names"], ["엔비디아", "AMD(어드밴스드 마이크로 디바이시스)"])
            self.assertEqual(snap["summary"]["total_sectors"], 1)
            self.assertEqual(snap["summary"]["enabled_sectors"], 1)
            self.assertEqual(snap["config_weights"], [])
            self.assertEqual(snap["how_to_use"], [])
            meta = load_sector_workbook_meta(path)
            self.assertTrue(meta["mapping_loaded"])

    def test_name_code_mismatch_and_nonfinite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map.xlsx"
            cache = Path(tmp) / "cache.json"
            _write_workbook(path, sheets={"US_KR_Sector_Mapping"}, mismatch=True, nan_return=False)
            cache.write_text(
                json.dumps({"tickers": {"SMH": {"return_pct": math.nan}, "SOXX": {"return_pct": math.inf}}}),
                encoding="utf-8",
            )
            snap = heatmap_snapshot(map_path=str(path), cache_path=str(cache))
            dumped = json.dumps(snap, allow_nan=False)
            self.assertNotIn("NaN", dumped)
            row = snap["sectors"][0]
            self.assertEqual(len(row["kr_names"]), 3)
            self.assertEqual(len(row["kr_codes"]), 2)
            self.assertEqual(len(row["kr_pairs"]), 3)
            self.assertEqual(row["kr_pairs"][2]["code"], "")
            self.assertIsNone(row["us_return_pct"])
            self.assertTrue(row["effective_us_score"] is None or math.isfinite(row["effective_us_score"]))

    def test_load_sector_mapping_contract(self) -> None:
        by_sector, by_kr = load_sector_mapping("config/data/us_kr_sector_mapping.xlsx")
        self.assertGreaterEqual(len(by_sector), 36)
        self.assertIn("IT_AI_GPU", by_sector)
        self.assertIn("000660", by_kr)
        match = by_sector["IT_AI_GPU"]
        self.assertTrue(match.us_tickers)
        self.assertTrue(match.kr_codes)

    def test_missing_file_does_not_raise(self) -> None:
        snap = heatmap_snapshot(map_path="config/data/does-not-exist-sector.xlsx")
        json.dumps(snap, allow_nan=False)
        self.assertEqual(snap["sectors"], [])
        self.assertFalse(snap["mapping_loaded"])


if __name__ == "__main__":
    unittest.main()
