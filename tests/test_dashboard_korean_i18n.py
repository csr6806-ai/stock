"""대시보드 한글 라벨·경고 변환."""

from __future__ import annotations

import unittest
from pathlib import Path

from dashboard.data_loader import (
    defer_status_label,
    format_warning_ko,
    mode_label,
    price_source_label,
    source_label,
    status_label,
)

ROOT = Path(__file__).resolve().parent.parent


class DashboardKoreanI18nTest(unittest.TestCase):
    def test_label_maps_and_fallback(self) -> None:
        self.assertEqual(source_label("auto_stop"), "자동 손절·익절")
        self.assertEqual(source_label("deferred_sell"), "보류 매도")
        self.assertEqual(source_label("external:삼증"), "외부 보유(삼증)")
        self.assertEqual(source_label("external:한투"), "외부 보유(한투)")
        self.assertEqual(source_label("mystery"), "기타 출처")
        self.assertEqual(status_label("deferred"), "매도 보류")
        self.assertEqual(status_label("waiting"), "대기 중")
        self.assertEqual(status_label("not-a-status"), "기타 상태")
        self.assertEqual(mode_label("paper"), "모의투자")
        self.assertEqual(mode_label("real"), "실전투자")
        self.assertEqual(mode_label("live"), "기타 모드")
        self.assertEqual(price_source_label("snapshot"), "최신 스냅샷")
        self.assertEqual(price_source_label("holding_field"), "보유장부 기록가")
        self.assertEqual(price_source_label("avg_price_fallback"), "평단가 대체(시세 없음)")
        self.assertEqual(price_source_label("mixed_snapshot_holding"), "최신 스냅샷과 보유장부 기록가")
        self.assertEqual(price_source_label("mixed_fallback"), "일부 평단가 대체(시세 없음)")
        self.assertEqual(price_source_label("broker"), "기타 가격 기준")
        self.assertEqual(
            format_warning_ko("external_snapshot:ledger_empty"),
            "보유 장부가 비어 최근 점검 기록으로 외부 보유를 표시합니다",
        )
        self.assertEqual(defer_status_label("executed"), "유예 후 실행")
        self.assertEqual(defer_status_label("weird_code"), "기타 상태")

    def test_warning_codes_to_korean(self) -> None:
        self.assertEqual(format_warning_ko("missing:auto_stops.json"), "파일 없음: auto_stops.json")
        self.assertEqual(format_warning_ko("corrupt:deferred_sells.json"), "파일 손상: deferred_sells.json")
        self.assertEqual(format_warning_ko("daily_pnl:empty_trips"), "일별 손익: 완료된 매매 기록 없음")
        self.assertEqual(format_warning_ko("analytics_paper:RuntimeError"), "분석 데이터 조회 오류(모의투자)")
        self.assertEqual(format_warning_ko("trade_review:ValueError"), "매매복기 조회 오류")
        self.assertEqual(format_warning_ko("advice:OSError"), "조언 기록 조회 오류")
        self.assertEqual(format_warning_ko("loss_min:KeyError"), "손실 복구 계산 오류")

    def test_login_copy_has_no_backticks_or_old_readonly_line(self) -> None:
        html = (ROOT / "dashboard" / "templates" / "login.html").read_text(encoding="utf-8")
        self.assertNotIn("`", html)
        self.assertNotIn("읽기 전용 매매 모니터링", html)
        self.assertIn("실주문 불가", html)

    def test_index_drops_listed_english_ui_text(self) -> None:
        html = (ROOT / "dashboard" / "templates" / "index.html").read_text(encoding="utf-8")
        for token in (
            "PnL 정렬",
            "PnL전체",
            "관련 SCHEDULE",
            "SSE on",
            "poll5s",
            "health 복사",
            "sync 후",
            "paper ${",
            "피드CSV",
            "토스트ON",
        ):
            self.assertNotIn(token, html)
        self.assertIn("손익 정렬", html)
        self.assertIn("실시간 켜짐", html)
        self.assertIn("모의투자", html)
        self.assertIn("PLAYBOOK_FALLBACK_KO", html)
        self.assertIn("PRICE_SOURCE_KO", html)


if __name__ == "__main__":
    unittest.main()
