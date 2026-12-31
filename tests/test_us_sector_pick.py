"""미국 세분화 섹터 가중 — 매핑·점수·블렌드·폴백·리포트.
python -m unittest tests.test_us_sector_pick
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from overseas.sector_map import (
    SectorMatch,
    SectorQuote,
    UsSectorContext,
    align_bonus_pts,
    apply_headwind,
    blend_rank_score,
    build_context,
    effective_us_score,
    format_us_sector_report,
    load_sector_mapping,
    raw_sector_score,
    resolve_weight,
    score_stock,
)
from trading.kiwoom_tr_manager import FlowData
from trading.morning_pick import MorningItem, MorningResult, morning_blocks, morning_us_ok_relax_pts
from trading.nextday_pick import PickResult, _compute_rank_score, pick_blocks
from trading.smart_score import SmartScore

_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002700-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "]+"
)

_CFG = {
    "us_sector_enabled": True,
    "us_sector_map_path": "config/data/us_kr_sector_mapping.xlsx",
    "us_sector_weight_morning": 0.55,
    "us_sector_weight_pick": 0.50,
    "us_sector_weight_by_regime": {"BULL": 0.55, "SIDEWAYS": 0.50, "BEAR": 0.60},
    "us_sector_return_scale": 10.0,
    "us_sector_min_score": {"BULL": 45.0, "SIDEWAYS": 50.0, "BEAR": 55.0},
    "us_sector_headwind_penalty": {"BULL": 5.0, "SIDEWAYS": 7.0, "BEAR": 10.0},
    "us_sector_corr_mult": {"상": 1.0, "중": 0.8, "하": 0.5},
    "us_sector_cache_ttl_sec": 1800,
    "us_sector_max_stale_hours": 12,
    "leader_bonus_per_pt": 1.0,
    "leader_bonus_cap": 8.0,
    "multi_cond_bonus_per_extra": 2.0,
    "multi_cond_bonus_cap": 6.0,
    "use_composite_rank_key": True,
}


def _score(total: int) -> SmartScore:
    return SmartScore(total=total, conclusion=f"{total}점", sections=[], factors=[])


def _flow(code: str, name: str) -> FlowData:
    data = FlowData(stk_cd=code, stk_nm=name)
    data.investor = [SimpleNamespace()]
    data.prices = [("20261231", 10000)]
    return data


class MappingLoadTest(unittest.TestCase):
    def test_excel_mapping_and_six_digit_codes(self) -> None:
        by_sector, by_kr = load_sector_mapping("config/data/us_kr_sector_mapping.xlsx")
        self.assertGreaterEqual(len(by_sector), 36)
        self.assertIn("IT_AI_GPU", by_sector)
        match = by_sector["IT_AI_GPU"]
        self.assertIn("000660", match.kr_codes)
        self.assertTrue(all(len(code) == 6 and code.isdigit() for code in match.kr_codes))
        self.assertIn("000660", by_kr)
        self.assertEqual(by_kr["000660"][0].kr_codes[0].zfill(6), by_kr["000660"][0].kr_codes[0])
        for codes in by_kr:
            self.assertEqual(len(codes), 6)
            self.assertTrue(codes.isdigit())

    def test_mapping_reuses_index_until_file_changes(self) -> None:
        import openpyxl
        from overseas import sector_map

        sector_map._MAPPING_CACHE.clear()
        calls = {"n": 0}
        real = openpyxl.load_workbook

        def wrapped(*args, **kwargs):
            calls["n"] += 1
            return real(*args, **kwargs)

        with mock.patch("openpyxl.load_workbook", side_effect=wrapped):
            first, _ = load_sector_mapping("config/data/us_kr_sector_mapping.xlsx")
            second, _ = load_sector_mapping("config/data/us_kr_sector_mapping.xlsx")
        self.assertEqual(calls["n"], 1)
        self.assertEqual(set(first), set(second))


class ScoreMathTest(unittest.TestCase):
    def test_clamp_and_correlation_multiplier(self) -> None:
        self.assertEqual(raw_sector_score(20.0, 10.0), 100.0)
        self.assertEqual(raw_sector_score(-20.0, 10.0), 0.0)
        self.assertEqual(raw_sector_score(2.45, 10.0), 74.5)
        raw = 74.5
        self.assertAlmostEqual(effective_us_score(raw, "상", _CFG["us_sector_corr_mult"]), 74.5)
        self.assertAlmostEqual(effective_us_score(raw, "중", _CFG["us_sector_corr_mult"]), 50.0 + 24.5 * 0.8)
        self.assertAlmostEqual(effective_us_score(raw, "하", _CFG["us_sector_corr_mult"]), 50.0 + 24.5 * 0.5)

    def test_blend_keeps_us_weight_at_least_half(self) -> None:
        morning_w = resolve_weight(_CFG, pick_mode="morning", regime="SIDEWAYS", regime_known=False)
        pick_w = resolve_weight(_CFG, pick_mode="nextday", regime="SIDEWAYS", regime_known=False)
        self.assertEqual(morning_w, 0.55)
        self.assertEqual(pick_w, 0.50)
        self.assertGreaterEqual(morning_w, 0.50)
        self.assertGreaterEqual(pick_w, 0.50)
        self.assertEqual(resolve_weight(dict(_CFG, us_sector_weight_morning=0.20), pick_mode="morning", regime="", regime_known=False), 0.50)
        self.assertEqual(resolve_weight(dict(_CFG, us_sector_weight_pick=0.95), pick_mode="nextday", regime="", regime_known=False), 0.80)
        self.assertEqual(resolve_weight(_CFG, pick_mode="morning", regime="BEAR", regime_known=True), 0.60)
        promoted = dict(_CFG, us_sector_weight_morning=0.65, us_sector_weight_use_mode=True)
        self.assertEqual(resolve_weight(promoted, pick_mode="morning", regime="BEAR", regime_known=True), 0.65)
        kr = 68.0
        us = 74.5
        morning = blend_rank_score(kr, us, morning_w)
        pick = blend_rank_score(kr, us, pick_w)
        self.assertAlmostEqual(morning, us * 0.55 + kr * 0.45)
        self.assertAlmostEqual(pick, us * 0.50 + kr * 0.50)
        score = _score(68)
        meta = {"w_us": 0.55, "effective_us_score": 74.5, "headwind": False}
        blended = _compute_rank_score(score, _CFG, us_meta=meta)
        self.assertAlmostEqual(blended, 74.5 * 0.55 + 68.0 * 0.45)

    def test_headwind_penalty_below_min_score(self) -> None:
        meta = apply_headwind(
            {"w_us": 0.50, "effective_us_score": 44.0},
            _CFG,
            "SIDEWAYS",
        )
        self.assertTrue(meta["headwind"])
        self.assertEqual(meta["reason"], "US_SECTOR_HEADWIND")
        self.assertEqual(meta["headwind_penalty"], 7.0)
        final = blend_rank_score(70.0, 44.0, 0.50, headwind_penalty=meta["headwind_penalty"])
        self.assertAlmostEqual(final, 44.0 * 0.5 + 70.0 * 0.5 - 7.0)
        ok = apply_headwind({"w_us": 0.50, "effective_us_score": 50.0}, _CFG, "SIDEWAYS")
        self.assertFalse(ok["headwind"])


class FallbackTest(unittest.TestCase):
    def test_map_missing_falls_back_to_domestic(self) -> None:
        cfg = dict(_CFG, us_sector_map_path="config/data/missing-us-sector-map.xlsx")
        with tempfile.TemporaryDirectory() as tmp:
            cfg["us_sector_cache_path"] = str(Path(tmp) / "cache.json")
            ctx = build_context("host", cfg, pick_mode="nextday", regime="SIDEWAYS", quote_fn=lambda *a, **k: None)
        self.assertFalse(ctx.map_ok)
        self.assertEqual(ctx.fallback_used, "MAP_MISSING")
        self.assertEqual(ctx.weight, 0.0)
        meta = score_stock("000660", ctx)
        self.assertEqual(meta["fallback_used"], "MAP_MISSING")
        self.assertEqual(meta["w_us"], 0.0)

    def test_sector_api_failure_uses_qqq_spy_proxy(self) -> None:
        match = SectorMatch("IT_AI_GPU", "AI 반도체·GPU", ["SMH"], ["NVDA"], "상", ["000660"])
        ctx = UsSectorContext(
            enabled=True,
            map_ok=True,
            weight=0.55,
            matches_by_kr={"000660": [match]},
            quotes={"IT_AI_GPU": SectorQuote("IT_AI_GPU", ok=False)},
            proxy_return_pct=1.2,
            cfg=_CFG,
        )
        meta = score_stock("660", ctx)
        self.assertEqual(meta["fallback_used"], "PROXY_QQQ_SPY")
        self.assertAlmostEqual(meta["us_return_pct"], 1.2)
        self.assertAlmostEqual(meta["effective_us_score"], 62.0)
        self.assertEqual(meta["w_us"], 0.55)

    def test_unmapped_code_uses_proxy_or_neutral(self) -> None:
        ctx = UsSectorContext(
            enabled=True,
            map_ok=True,
            weight=0.50,
            matches_by_kr={},
            proxy_return_pct=0.5,
            cfg=_CFG,
        )
        meta = score_stock("123456", ctx)
        self.assertEqual(meta["fallback_used"], "UNMAPPED")
        self.assertAlmostEqual(meta["effective_us_score"], 55.0)
        bare = UsSectorContext(enabled=True, map_ok=True, weight=0.50, matches_by_kr={}, proxy_return_pct=None, cfg=_CFG)
        missed = score_stock("123456", bare)
        self.assertEqual(missed["fallback_used"], "UNMAPPED")
        self.assertEqual(missed["w_us"], 0.0)
        self.assertEqual(missed["effective_us_score"], 50.0)


class LeadBlendTest(unittest.TestCase):
    def test_lead_ticker_blends_into_sector_return(self) -> None:
        match = SectorMatch("IT_AI_GPU", "AI 반도체·GPU", ["SMH"], ["NVDA"], "상", ["000660"])
        ctx = UsSectorContext(
            enabled=True,
            map_ok=True,
            weight=0.55,
            matches_by_kr={"000660": [match]},
            quotes={"IT_AI_GPU": SectorQuote("IT_AI_GPU", return_pct=2.0, ok=True)},
            lead_returns={"IT_AI_GPU": 4.0},
            cfg={**_CFG, "us_lead_blend_enabled": True, "us_lead_blend_weight": 0.30},
        )
        meta = score_stock("000660", ctx)
        self.assertAlmostEqual(meta["us_return_pct"], 2.6)
        self.assertAlmostEqual(meta["sector_return_pct"], 2.0)
        self.assertAlmostEqual(meta["lead_return_pct"], 4.0)
        self.assertAlmostEqual(meta["effective_us_score"], 76.0)

    def test_missing_lead_keeps_sector_return(self) -> None:
        match = SectorMatch("IT_AI_GPU", "AI 반도체·GPU", ["SMH"], ["NVDA"], "상", ["000660"])
        ctx = UsSectorContext(
            enabled=True,
            map_ok=True,
            weight=0.55,
            matches_by_kr={"000660": [match]},
            quotes={"IT_AI_GPU": SectorQuote("IT_AI_GPU", return_pct=2.0, ok=True)},
            cfg={**_CFG, "us_lead_blend_enabled": True, "us_lead_blend_weight": 0.30},
        )
        meta = score_stock("000660", ctx)
        self.assertAlmostEqual(meta["us_return_pct"], 2.0)
        self.assertIsNone(meta["lead_return_pct"])


class MorningOkRelaxTest(unittest.TestCase):
    _US = {
        "sector_return_pct": 1.2,
        "us_return_pct": 1.1,
        "lead_return_pct": 0.0,
        "corr_strength": "상",
    }
    _CFG = {"us_morning_ok_relax_pts": 3, "us_morning_ok_min_us_pct": 1.0}

    def test_near_miss_becomes_ok_when_us_tailwind(self) -> None:
        relax = morning_us_ok_relax_pts(self._US, self._CFG, score_total=58, ok_min=60, downtrend=False)
        self.assertEqual(relax, 3)
        item = MorningItem(_flow("000660", "SK하이닉스"), _score(58), ok_min_score=60 - relax, ok_relaxed=True)
        self.assertEqual(item.verdict[0], "[OK]")
        self.assertIn("미국 강세로 추천 기준 완화", item.verdict[1])

    def test_more_than_three_points_short_stays_watch(self) -> None:
        relax = morning_us_ok_relax_pts(self._US, self._CFG, score_total=56, ok_min=60, downtrend=False)
        self.assertEqual(relax, 0)
        item = MorningItem(_flow("000660", "SK하이닉스"), _score(56), ok_min_score=60)
        self.assertEqual(item.verdict[0], "[WATCH]")

    def test_downtrend_or_missing_lead_does_not_relax(self) -> None:
        self.assertEqual(
            morning_us_ok_relax_pts(self._US, self._CFG, score_total=58, ok_min=60, downtrend=True),
            0,
        )
        missing = dict(self._US, lead_return_pct=None)
        self.assertEqual(
            morning_us_ok_relax_pts(missing, self._CFG, score_total=58, ok_min=60, downtrend=False),
            0,
        )
        weak_lead = dict(self._US, lead_return_pct=-0.2)
        self.assertEqual(
            morning_us_ok_relax_pts(weak_lead, self._CFG, score_total=58, ok_min=60, downtrend=False),
            0,
        )
        low_corr = dict(self._US, corr_strength="하")
        self.assertEqual(
            morning_us_ok_relax_pts(low_corr, self._CFG, score_total=58, ok_min=60, downtrend=False),
            0,
        )


class AlignBonusTest(unittest.TestCase):
    def test_bonus_only_when_sector_and_lead_are_up(self) -> None:
        cfg = {"us_align_bonus_pts": 2.0}
        self.assertEqual(align_bonus_pts({"sector_return_pct": 1.2, "lead_return_pct": 0.4}, cfg), 2.0)
        self.assertEqual(align_bonus_pts({"sector_return_pct": 1.2, "lead_return_pct": -0.1}, cfg), 0.0)
        self.assertEqual(align_bonus_pts({"sector_return_pct": -0.3, "lead_return_pct": 0.8}, cfg), 0.0)
        self.assertEqual(align_bonus_pts({"sector_return_pct": 1.2, "lead_return_pct": None}, cfg), 0.0)

    def test_rank_score_adds_align_bonus_without_excluding(self) -> None:
        score = _score(70)
        base = _compute_rank_score(score, _CFG, us_meta={"w_us": 0.5, "effective_us_score": 70.0})
        boosted = _compute_rank_score(
            score,
            _CFG,
            us_meta={"w_us": 0.5, "effective_us_score": 70.0, "align_bonus": 2.0},
        )
        self.assertAlmostEqual(boosted, base + 2.0)


class ReportFormatTest(unittest.TestCase):
    def test_telegram_report_has_no_emoji(self) -> None:
        text = format_us_sector_report(
            [
                {
                    "name": "SK하이닉스",
                    "code": "000660",
                    "sub_sector": "AI 반도체·GPU",
                    "sector_code": "IT_AI_GPU",
                    "us_return_pct": 2.45,
                    "effective_us_score": 74.5,
                    "corr_strength": "상",
                    "corr_mult": 1.0,
                    "kr_rank_score": 68.0,
                    "final_score": 71.6,
                    "fallback_used": "",
                    "headwind": False,
                }
            ],
            pick_mode="morning",
            weight=0.55,
            sectors_ok=34,
            sectors_total=36,
            sectors_fallback=2,
            as_of="2026-12-31 09:30",
        )
        self.assertIn("====================", text)
        self.assertIn("[1] 미국 세분화 섹터 가중 반영 요약", text)
        self.assertIn("동조 가점: 없음", text)
        self.assertIn("* 적용 모드: 오전 매수 후보 (US 55% / 국내 45%)", text)
        self.assertIn("* 미국 섹터 데이터:", text)
        self.assertIn("- [1위] SK하이닉스 (000660)", text)
        self.assertIn("> 판단:", text)
        self.assertIsNone(_EMOJI_RE.search(text))

        result = PickResult(
            cond_seq="0",
            cond_name="조건",
            found=1,
            ranked=[(_flow("000660", "SK하이닉스"), _score(68))],
            pick_mode="nextday",
            us_weight=0.50,
            us_sectors_ok=34,
            us_sectors_total=36,
            us_sectors_fallback=2,
            us_as_of="2026-12-31 21:00",
            us_sector_by_code={
                "000660": {
                    "name": "SK하이닉스",
                    "code": "000660",
                    "sub_sector": "AI 반도체·GPU",
                    "sector_code": "IT_AI_GPU",
                    "us_return_pct": 2.45,
                    "effective_us_score": 74.5,
                    "corr_strength": "상",
                    "corr_mult": 1.0,
                    "kr_rank_score": 68.0,
                    "final_score": 71.25,
                    "fallback_used": "",
                    "w_us": 0.50,
                }
            },
        )
        with mock.patch("trading.nextday_pick.format_gap_filter_report", return_value="갭 요약"):
            with mock.patch("trading.nextday_pick.score_breakdown_lines", return_value=["* 구성: 테스트"]):
                with mock.patch("trading.nextday_pick.support_watch", return_value=""):
                    blocks = pick_blocks(result, top_n=3)
        joined = "\n".join(blocks)
        self.assertIn("[1] 미국 세분화 섹터 가중 반영 요약", joined)
        self.assertIn("* 적용 모드: 내일의 매수 후보 (US 50% / 국내 50%)", joined)
        self.assertIsNone(_EMOJI_RE.search(joined))

        morning = MorningResult(
            cond_seq="0",
            cond_name="조건",
            found=1,
            items=[
                MorningItem(
                    _flow("000660", "SK하이닉스"),
                    _score(72),
                    ok_min_score=70,
                    us_sector=result.us_sector_by_code["000660"],
                )
            ],
            top_n=2,
            ok_min_score=70,
            us_weight=0.55,
            us_sectors_ok=34,
            us_sectors_total=36,
            us_sectors_fallback=2,
            us_as_of="2026-12-31 09:30",
            us_sector_by_code=result.us_sector_by_code,
        )
        with mock.patch("trading.morning_pick.format_gap_filter_report", return_value="갭 요약"):
            with mock.patch("trading.nextday_pick.score_breakdown_lines", return_value=["* 구성: 테스트"]):
                with mock.patch("trading.nextday_pick.support_watch", return_value=""):
                    m_blocks = morning_blocks(morning)
        m_text = "\n".join(m_blocks)
        self.assertIn("[1] 미국 세분화 섹터 가중 반영 요약", m_text)
        self.assertIn("* 적용 모드: 오전 매수 후보 (US 55% / 국내 45%)", m_text)
        self.assertIsNone(_EMOJI_RE.search(m_text))


if __name__ == "__main__":
    unittest.main()
