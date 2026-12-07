"""WR21~WR23 타사 계좌 심층·교차 리스크.  python -m unittest tests.test_watch_real_depth"""

from __future__ import annotations

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from trading.external_account import ExternalPortfolio, Holding, PositionEval
from trading.report_format import format_external_account_report
from trading.watch_real_depth import (
    build_cross_account_risk,
    build_depth_brief,
    enrich_diagnosis_payload,
)


def _pf(account: str = "삼증") -> ExternalPortfolio:
    return ExternalPortfolio(
        account,
        "삼성증권",
        [
            PositionEval(Holding("005930", "삼성전자", 100, 70000.0, opened_at="2026-01-01"), 72000, 0.5),
            PositionEval(Holding("000660", "SK하이닉스", 50, 200000.0, opened_at="2026-11-01"), 180000, -1.0),
            PositionEval(Holding("035420", "NAVER", 10, 200000.0, opened_at="2026-12-01"), 210000, 1.0),
        ],
        run_at=datetime(2026, 12, 6, 11, 0),
    )


class DepthBriefTest(unittest.TestCase):
    def test_sector_and_peak_and_stagnant(self) -> None:
        pf = _pf()
        state = {
            "005930": {"peak_pnl_pct": 12.0, "action": "partial_take", "action_label": "부분 매도 50%", "score": 70},
            "000660": {
                "peak_pnl_pct": -5.0,
                "action": "missed_stop_exit",
                "action_label": "손절 놓침·전량 정리",
                "soft_exit_ignored_count": 2,
            },
        }
        morning = {"000660": -2.0, "005930": 1.0}
        with patch("trading.watch_real_depth._cfg", return_value={
            "depth_brief": True,
            "depth_sector_pct": 40,
            "depth_peak_drawdown_pct": 3.0,
            "concentration_pct": 20,
        }), patch(
            "trading.watch_real_depth._sector_of",
            side_effect=lambda code, host=None: {"005930": "반도체", "000660": "반도체", "035420": "인터넷"}.get(code, "미분류"),
        ), patch(
            "trading.external_watch_state.get_account_state", return_value=state
        ), patch(
            "trading.watch_real_depth._morning_pnl_by_code", return_value=morning
        ), patch(
            "trading.external_account.holding_days",
            side_effect=lambda h, **kw: {"005930": 20, "000660": 8, "035420": 1}.get(h.code),
        ), patch(
            "utils.settings.get_position_action",
            return_value={"stagnant_days": 5, "stagnant_max_return_pct": 5.0},
        ):
            brief = build_depth_brief(pf)

        text = "\n".join(brief.lines)
        self.assertIn("[심층 리스크]", text)
        self.assertIn("섹터 쏠림 반도체", text)
        self.assertIn("고점 반납 삼성전자", text)
        self.assertIn("당일 변화 SK하이닉스", text)
        self.assertIn("직전 분석 SK하이닉스", text)
        self.assertIn("soft-exit 무시 2회", text)
        self.assertGreaterEqual(brief.sector_weights.get("반도체", 0), 40)

    def test_disabled(self) -> None:
        with patch("trading.watch_real_depth._cfg", return_value={"depth_brief": False}):
            self.assertEqual(build_depth_brief(_pf()).lines, [])


class CrossAccountTest(unittest.TestCase):
    def test_duplicate_and_sector(self) -> None:
        hantu = [
            SimpleNamespace(code="005930", name="삼성전자", qty=10, cost=700_000),
            SimpleNamespace(code="035420", name="NAVER", qty=5, cost=1_000_000),
        ]
        sam = [
            SimpleNamespace(code="005930", name="삼성전자", qty=20, cost=1_400_000),
            SimpleNamespace(code="000660", name="SK하이닉스", qty=5, cost=900_000),
        ]

        class FakeMgr:
            def account_names(self):
                return ["한투", "삼증"]

            def holdings(self, account):
                return hantu if account == "한투" else sam

        with patch("trading.watch_real_depth._cfg", return_value={
            "cross_account_risk": True,
            "cross_dup_min_accounts": 2,
            "cross_sector_pct": 40,
        }), patch(
            "trading.external_account.manager", FakeMgr()
        ), patch(
            "trading.watch_real_depth._sector_of",
            side_effect=lambda code, host=None: {
                "005930": "반도체",
                "000660": "반도체",
                "035420": "인터넷",
            }.get(code, "미분류"),
        ):
            cross = build_cross_account_risk()

        text = "\n".join(cross.lines)
        self.assertIn("중복보유 삼성전자", text)
        self.assertIn("한투+삼증", text)
        self.assertIn("합산 섹터 쏠림 반도체", text)
        self.assertEqual(len(cross.duplicates), 1)


class EnrichAndReportTest(unittest.TestCase):
    def test_enrich_payload(self) -> None:
        pf = _pf()
        data = {"account": "삼증", "positions": []}
        with patch("trading.watch_real_depth.build_depth_brief") as depth, patch(
            "trading.watch_real_depth.build_cross_account_risk"
        ) as cross:
            depth.return_value = SimpleNamespace(payload={"sector_weights": {"반도체": 60}})
            cross.return_value = SimpleNamespace(payload={"accounts": 2, "duplicates": []})
            out = enrich_diagnosis_payload(data, pf)
        self.assertEqual(out["depth_risk"]["sector_weights"]["반도체"], 60)
        self.assertEqual(out["cross_account_risk"]["accounts"], 2)

    def test_eval_report_includes_depth(self) -> None:
        pf = _pf()
        with patch(
            "trading.watch_real_depth.format_depth_sections",
            return_value=["[심층 리스크]", "* 테스트 라인", "", "[교차계좌 리스크]", "* 중복 없음"],
        ):
            text = format_external_account_report(pf, None)
        self.assertIn("[심층 리스크]", text)
        self.assertIn("[교차계좌 리스크]", text)
        self.assertIn("테스트 라인", text)


if __name__ == "__main__":
    unittest.main()
