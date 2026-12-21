"""VI 반복 차단 · ka10054 Fail-closed 단위 테스트."""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest import mock

from trading import safety_guard as sg
from trading.auto_buy import BuyCandidate, format_vi_guard_report, skip_bucket, summarize_skips

NOW = datetime(2026, 10, 19, 10, 30, 0)

CFG = {
    "enabled": True,
    "vi_cooldown_min": 10,
    "vi_max_daily_count": 2,
    "vi_fail_closed_surge_pct": 10.0,
}


def _vi(start: str, release: str, kind: str = "동적") -> dict:
    return {"trde_cntr_proc_time": start, "virelis_time": release, "viaplc_tp": kind}


class CheckViRepeatTest(unittest.TestCase):
    def test_two_daily_blocks_after_cooldown(self) -> None:
        # 두 건 모두 쿨다운 경과 (09:05~09:07, 09:20~09:22) — 예전엔 통과
        events = [
            _vi("090500", "090700", "정적"),
            _vi("092000", "092200", "동적"),
        ]
        check = sg.check_vi(events, NOW, CFG)
        self.assertFalse(check.ok)
        self.assertIn("당일 VI 2회 누적", check.detail)
        self.assertIn("상한 2회", check.detail)

    def test_max_daily_zero_disabled(self) -> None:
        events = [
            _vi("090500", "090700"),
            _vi("092000", "092200"),
        ]
        cfg = {**CFG, "vi_max_daily_count": 0}
        check = sg.check_vi(events, NOW, cfg)
        self.assertTrue(check.ok)

    def test_one_event_still_ok_after_cooldown(self) -> None:
        events = [_vi("090500", "090700", "정적")]
        self.assertTrue(sg.check_vi(events, NOW, CFG).ok)


class CheckViFailClosedTest(unittest.TestCase):
    def test_api_fail_surge_hard_block(self) -> None:
        check = sg.check_vi(None, NOW, CFG, change_pct=12.0)
        self.assertFalse(check.ok)
        self.assertTrue(check.hard)
        self.assertTrue(check.blocking)
        self.assertIn("ka10054 조회 실패", check.detail)
        self.assertIn("+12.0%", check.detail)

    def test_api_fail_mild_passthrough(self) -> None:
        check = sg.check_vi(None, NOW, CFG, change_pct=2.0)
        self.assertIsNone(check.ok)
        self.assertFalse(check.hard)
        self.assertFalse(check.blocking)

    def test_api_fail_none_change_passthrough(self) -> None:
        check = sg.check_vi(None, NOW, CFG, change_pct=None)
        self.assertIsNone(check.ok)
        self.assertFalse(check.blocking)

    def test_missing_settings_keys_fallback(self) -> None:
        # 신규 키 누락 시 기본 2회·10% 폴백
        bare = {"vi_cooldown_min": 10}
        events = [_vi("090500", "090700"), _vi("092000", "092200")]
        check = sg.check_vi(events, NOW, bare)
        self.assertFalse(check.ok)
        self.assertIn("상한 2회", check.detail)
        surge = sg.check_vi(None, NOW, bare, change_pct=11.0)
        self.assertTrue(surge.blocking)


class ViReportAndSkipBucketTest(unittest.TestCase):
    def test_skip_bucket(self) -> None:
        self.assertEqual(
            skip_bucket("주문 실패: [안전장치 차단] VI 발동: 당일 VI 2회 누적 (상한 2회 도달)"),
            "안전장치·VI",
        )
        self.assertEqual(
            skip_bucket("주문 실패: [안전장치 차단] VI 발동: ka10054 조회 실패 + 급등(+11.4% >= 10%) 안전 차단"),
            "안전장치·VI",
        )

    def test_summarize_includes_error(self) -> None:
        c = BuyCandidate(
            rank=1,
            code="005930",
            name="삼성전자",
            score=70,
            sd_score=60,
            avg_value=100.0,
            stop=9400,
            error="주문 실패: [안전장치 차단] VI 발동: 당일 VI 2회 누적 (상한 2회 도달)",
        )
        text = summarize_skips([c])
        self.assertIn("안전장치·VI 1", text)

    def test_format_vi_guard_report(self) -> None:
        a = BuyCandidate(
            rank=1,
            code="005930",
            name="삼성전자",
            score=70,
            sd_score=60,
            avg_value=100.0,
            stop=9400,
            error="주문 실패: [안전장치 차단] VI 발동: 당일 VI 2회 누적 (상한 2회 도달)",
        )
        b = BuyCandidate(
            rank=2,
            code="000660",
            name="SK하이닉스",
            score=68,
            sd_score=55,
            avg_value=90.0,
            stop=9000,
            error="주문 실패: [안전장치 차단] VI 발동: ka10054 조회 실패 + 급등(+11.4% >= 10%) 안전 차단",
        )
        text = format_vi_guard_report([a, b])
        self.assertIn("[1] 장중 VI 변동성 안전장치 결과", text)
        self.assertIn("반복 VI 차단: 삼성전자(005930)", text)
        self.assertIn("API 장애 안전차단: SK하이닉스(000660)", text)
        self.assertIn("ka10054 미응답", text)
        self.assertIn("+11.4%", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


class GetSafetyGuardDefaultsTest(unittest.TestCase):
    def test_get_safety_guard_fills_vi_keys(self) -> None:
        with mock.patch(
            "utils.settings._merged_block",
            return_value={"enabled": True, "vi_cooldown_min": 10},
        ):
            from utils.settings import get_safety_guard

            cfg = get_safety_guard()
        self.assertEqual(cfg["vi_max_daily_count"], 2)
        self.assertEqual(cfg["vi_fail_closed_surge_pct"], 10.0)
        self.assertEqual(cfg["max_daily_buys"], 0)

    def test_legacy_max_daily_buys_migrates_to_unlimited(self) -> None:
        import json
        import tempfile
        from pathlib import Path
        import shutil
        from utils import settings as st

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
            default = root / "settings-default.json"
            settings = root / "settings.json"
            shutil.copy(src, default)
            raw = json.loads(default.read_text(encoding="utf-8"))
            raw["safety_guard"]["max_daily_buys"] = 10
            settings.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            with mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings):
                cfg = st.get_safety_guard()
            self.assertEqual(cfg["max_daily_buys"], 0)
            saved = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(saved["safety_guard"]["max_daily_buys"], 0)


if __name__ == "__main__":
    unittest.main()
