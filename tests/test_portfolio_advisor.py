"""타사 계좌 분석 — 수익률 우선 대응 액션 · AI 매매 지시 · 정보/분석 명령 분리.  python -m unittest tests.test_portfolio_advisor"""

import asyncio
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading import advisor_memory as advice_mem
from trading import portfolio_advisor as pa
from trading import position_action as act
from trading.external_account import ExternalPortfolio, Holding, PositionEval
from trading.report_format import format_external_account_report, format_external_analysis_report
from utils.gemini import QUOTA_ERROR_PREFIX

RULES = act.ActionRules()


def _pf() -> ExternalPortfolio:
    return ExternalPortfolio(
        "한투",
        "한국투자증권",
        [
            PositionEval(Holding("035720", "카카오", 881, 37770.0), 31700, 2.26),
            PositionEval(Holding("000250", "삼천당제약", 5, 197700.0), 215000, 1.0),
            PositionEval(Holding("000001", "X", 1, 1000.0), 0, None, "시세 없음"),
        ],
    )


def _item(total: int):
    br = SimpleNamespace(supply_100=total, chart_100=total, aux_100=50)
    return SimpleNamespace(total=total, score_breakdown=lambda: br)


def _analysis(diagnosis=None) -> act.AccountAnalysis:
    pf = _pf()
    out = act.AccountAnalysis(pf, RULES, diagnosis=diagnosis)
    for p, score in zip(pf.evaluated, (45, 85)):
        out.rows.append(act.PositionAnalysis(p, pf.weight_pct(p), act.determine_position_action(p.return_pct, score), _item(score)))
    return out


class DecisionMatrixTest(unittest.TestCase):
    def kind(self, ret, score):
        return act.determine_position_action(ret, score, RULES).kind

    def test_golden_stop_and_missed_zone(self) -> None:
        self.assertEqual(self.kind(-8.0, 99), act.FULL_STOP)
        self.assertEqual(self.kind(-9.0, None), act.FULL_STOP)
        self.assertEqual(self.kind(-16.07, 45), act.REBOUND_EXIT)
        self.assertEqual(self.kind(-16.07, 35), act.MISSED_STOP_EXIT)
        self.assertEqual(self.kind(-7.9, 99), act.HOLD)

    def test_full_take_profit_ignores_score(self) -> None:
        self.assertEqual(self.kind(20.0, 99), act.FULL_TAKE)
        self.assertEqual(self.kind(25.0, 30), act.FULL_TAKE)
        self.assertEqual(self.kind(21.0, None), act.FULL_TAKE)
        self.assertEqual(self.kind(19.9, 59), act.PARTIAL_TAKE)
        self.assertEqual(self.kind(12.0, 75), act.PARTIAL_TAKE)
        self.assertEqual(self.kind(12.0, 65), act.PARTIAL_TAKE)
        self.assertEqual(self.kind(7.9, 75), act.STRONG_HOLD)

    def test_let_profit_run(self) -> None:
        self.assertEqual(self.kind(0.1, 70), act.STRONG_HOLD)
        self.assertEqual(self.kind(5.72, 85), act.STRONG_HOLD)

    def test_warning_reduce(self) -> None:
        self.assertEqual(self.kind(0.0, 59), act.REDUCE)
        self.assertEqual(self.kind(-4.9, 30), act.REDUCE)
        self.assertEqual(self.kind(-4.9, 60), act.HOLD)

    def test_no_score_only_hard_stop(self) -> None:
        action = act.determine_position_action(3.0, None, RULES)
        self.assertEqual(action.kind, act.HOLD)
        self.assertIn("점수 산출 실패", action.reason)

    def test_thresholds_from_settings(self) -> None:
        with mock.patch("utils.settings.get_position_action", return_value={"hard_stop_pct": -3, "partial_sell_ratio": 0.3}):
            rules = act.ActionRules.from_settings()
        self.assertEqual(self.kind(-3.5, 90), act.HOLD)
        self.assertEqual(act.determine_position_action(-3.5, 90, rules).kind, act.FULL_STOP)
        self.assertEqual(rules.labels()[act.PARTIAL_TAKE], "부분 매도 30%")


class AnalyzeTest(unittest.TestCase):
    def test_scores_mapped_and_failures_noted(self) -> None:
        pf = _pf()
        kakao = SimpleNamespace(chart=SimpleNamespace(code="035720"), total=45)
        screen = SimpleNamespace(
            total=SimpleNamespace(ranked=[kakao], skipped=[], failed=["삼천당제약(000250)"]),
            hits=[],
        )
        with (
            mock.patch("trading.watch_screener.screen_watchlist", return_value=screen) as sw,
            mock.patch("trading.signal_log.record_position_actions") as recorded,
        ):
            out = act.analyze_external_account(pf, "host", rules=RULES)
        recorded.assert_called_once_with(out)
        self.assertIsNone(sw.call_args.kwargs["log_source"])
        self.assertTrue(sw.call_args.kwargs["include_all"])
        self.assertEqual([r.position.holding.name for r in out.rows], ["카카오", "삼천당제약"])
        self.assertEqual(out.rows[0].action.kind, act.REBOUND_EXIT)
        self.assertEqual(out.rows[1].total_score, None)
        self.assertEqual(out.rows[1].score_note, "수급 데이터 없음")
        self.assertEqual(out.rows[1].action.kind, act.PARTIAL_TAKE)
        self.assertEqual(out.rows[0].to_dict()["recommended_action"], "반등 시 탈출")


class PayloadTest(unittest.TestCase):
    def test_payload_has_actions_and_rules(self) -> None:
        data = pa.analysis_payload(_analysis())
        self.assertEqual([p["recommended_action"] for p in data["positions"]], ["반등 시 탈출", "부분 매도 50%"])
        self.assertEqual(data["positions"][0]["total_score"], 45)
        self.assertEqual(data["summary"]["action_counts"]["반등 시 탈출"], 1)
        self.assertEqual((data["rules"]["hard_stop_pct"], data["rules"]["take_profit_pct"]), (-8.0, 20.0))
        json.dumps(data, ensure_ascii=False)

    def test_system_prompt_rules(self) -> None:
        for phrase in ("기계적인 리스크 관리자", "딱 3줄", "물타기", "recommended_action"):
            self.assertIn(phrase, pa.ACTION_PROMPT)
        for phrase in ("쏠림", "loss_deadline_pct", "concentration_pct", "최대 4개"):
            self.assertIn(phrase, pa.DIAGNOSIS_PROMPT)

    def test_portfolio_payload_for_diagnosis(self) -> None:
        with mock.patch("utils.stock_lookup.lookup_stock_meta", return_value={"sector": "서비스업"}):
            data = pa.portfolio_payload(_pf(), rules={"loss_deadline_pct": -15, "concentration_pct": 20})
        self.assertEqual([p["name"] for p in data["positions"]], ["카카오", "삼천당제약"])
        self.assertEqual(data["positions"][0]["sector"], "서비스업")
        self.assertEqual(data["summary"]["price_failed"], ["X"])
        self.assertEqual(data["rules"]["concentration_pct"], 20)

    def test_clean_bullets_max_three(self) -> None:
        out = pa.clean_bullets(["- \u26a0\ufe0f [매도] A", "* [부분매도] B", "", "[보유유지] C", "D"])
        self.assertEqual(out, ["[매도] A", "[부분매도] B", "[보유유지] C"])


class DiagnosisTest(unittest.TestCase):
    def setUp(self) -> None:
        self._hist_tmp = tempfile.TemporaryDirectory()
        self._hist_orig = advice_mem.history_path()
        advice_mem.set_history_path(Path(self._hist_tmp.name) / "external_advice_history.json")

    def tearDown(self) -> None:
        advice_mem.set_history_path(self._hist_orig)
        self._hist_tmp.cleanup()

    def _run(self, payload, error=None) -> pa.AdvisorResult:
        async def fake_post(body, **kw):
            self.body = body
            return payload, error

        with mock.patch.object(pa, "post_gemini_async", fake_post):
            return asyncio.run(pa.get_ai_portfolio_diagnosis({"account": "한투"}))

    def test_success(self) -> None:
        text = json.dumps({"bullets": ["[매도] 카카오 881주 전량 시장가", "[보유유지] 삼천당제약", "[보유유지] 손절선 -5%"]})
        result = self._run({"candidates": [{"content": {"parts": [{"text": text}]}}]})
        self.assertEqual(len(result.bullets), 3)
        self.assertIn("물타기", self.body["systemInstruction"]["parts"][0]["text"])

    def test_quota_skip(self) -> None:
        self.assertTrue(self._run(None, f"{QUOTA_ERROR_PREFIX} 한도 초과").quota_skipped)

    def test_disabled_setting(self) -> None:
        with mock.patch("utils.settings.get_portfolio_advisor", return_value={"enabled": False}):
            self.assertIn("설정 off", pa.diagnose_account(_analysis()).skipped)
            self.assertIn("설정 off", pa.diagnose_portfolio(_pf()).skipped)

    def test_diagnosis_uses_diagnosis_prompt_and_four_bullets(self) -> None:
        bodies = []

        async def fake_post(body, **kw):
            bodies.append(body)
            text = json.dumps({"bullets": ["편중 리스크: A", "손익 현황: B", "대응 조언: C", "대응 조언: D", "E"]})
            return {"candidates": [{"content": {"parts": [{"text": text}]}}]}, None

        with (
            mock.patch.object(pa, "post_gemini_async", fake_post),
            mock.patch("utils.stock_lookup.lookup_stock_meta", return_value={}),
            mock.patch("utils.settings.get_portfolio_advisor", return_value={"enabled": True}),
        ):
            result = pa.diagnose_portfolio(_pf())
        self.assertEqual(len(result.bullets), 4)
        self.assertEqual(bodies[0]["systemInstruction"]["parts"][0]["text"], pa.DIAGNOSIS_PROMPT)


class ReportTest(unittest.TestCase):
    def test_info_report_ai_block_and_points_to_anal(self) -> None:
        plain = format_external_account_report(_pf())
        self.assertNotIn("[AI", plain)
        self.assertNotIn("종합스코어", plain)
        self.assertTrue(plain.endswith("watch real anal 한투"))
        text = format_external_account_report(_pf(), pa.AdvisorResult(["편중 리스크: A", "대응 조언: B"], model="m"))
        self.assertIn("[AI 계좌 종합 점검 결과]\n- 편중 리스크: A\n- 대응 조언: B\n> AI 참고 의견 (m)", text)
        self.assertTrue(text.endswith("watch real anal 한투"))
        skipped = format_external_account_report(_pf(), pa.AdvisorResult(skipped="AI 응답 시간 초과(전체 150초)"))
        self.assertIn("* SKIP — AI 응답 시간 초과(전체 150초)", skipped)

    def test_analysis_report(self) -> None:
        text = format_external_analysis_report(_analysis(pa.AdvisorResult(["[매도] 카카오 881주 전량"], model="m")))
        self.assertIn("[1] [한투] 계좌 분석 · 포지션 대응 (수익률 우선)", text)
        self.assertIn("반등 시 탈출 1", text)
        self.assertIn("1. 카카오 [반등 시 탈출]\n - 수익률: -16.07% (비중:", text)
        self.assertIn(" - 종합스코어: 45점 (수급 45 · 차트 45 · 환경·재료 50)", text)
        self.assertIn("2. 삼천당제약 [부분 매도 50%]", text)
        self.assertIn("[AI 매매 실행 지시]\n- [매도] 카카오 881주 전량\n> AI 참고 의견 (m)", text)
        self.assertNotIn("035720", text)


class CommandFlowTest(unittest.TestCase):
    def _patches(self, cmd):
        return [
            mock.patch.object(cmd, "_host", return_value="host"),
            mock.patch.object(cmd, "_account_or_err", return_value="한투"),
            mock.patch.object(cmd.manager, "holdings", return_value=[1, 2]),
            mock.patch.object(cmd, "send_message_get_id", return_value=77),
            mock.patch.object(cmd, "calculate_external_portfolio", return_value=_pf()),
        ]

    def test_info_and_anal_are_separate(self) -> None:
        from telegram.commands import watch_real_cmd as cmd

        class _Inline:
            def __init__(self, target, **kw):
                self.target = target

            def start(self):
                self.target()

        with ExitStack() as stack:
            for p in self._patches(cmd):
                stack.enter_context(p)
            edit = stack.enter_context(mock.patch.object(cmd, "edit_message"))
            stack.enter_context(mock.patch.object(cmd.threading, "Thread", _Inline))
            analyze = stack.enter_context(mock.patch.object(cmd, "analyze_external_account", return_value=_analysis()))
            stack.enter_context(mock.patch.object(cmd, "diagnose_account", return_value=pa.AdvisorResult(["[매도] 카카오"])))
            stack.enter_context(
                mock.patch.object(cmd, "diagnose_portfolio", return_value=pa.AdvisorResult(["편중 리스크: 카카오"]))
            )
            stack.enter_context(mock.patch.object(cmd, "start_locked", side_effect=lambda name, job: job()))
            self.assertEqual(cmd.handle_watch_real("한투"), "")
            info = edit.call_args[0][1]
            analyze.assert_not_called()
            self.assertEqual(cmd.handle_watch_real("anal 한투"), "")
            report = edit.call_args[0][1]
        self.assertIn("[보유 종목 현황]", info)
        self.assertIn("[AI 계좌 종합 점검 결과]\n- 편중 리스크: 카카오", info)
        self.assertNotIn("[AI 매매 실행 지시]", info)
        self.assertNotIn("[AI 계좌 종합 점검 결과]", report)
        self.assertIn("[반등 시 탈출]", report)
        self.assertIn("- [매도] 카카오", report)


if __name__ == "__main__":
    unittest.main()
