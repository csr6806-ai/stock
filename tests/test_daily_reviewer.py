"""매일 오전 AI 시스템 점검 브리핑.  python -m unittest tests.test_daily_reviewer"""

import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from telegram import daily_reviewer as dr

DATA = {
    "review_topic": "청산 사유별 기대값 대시보드",
    "developer": "개발 관점",
    "trader": "트레이더 관점",
    "ai_expert": "AI 관점",
    "improve_type": "공통화",
    "improve_target": "trading/trade_log.py _abs_int · trading/auto_stop.py _abs_int",
    "improve_problem": "같은 숫자 파싱 함수가 여러 파일에 중복",
    "improve_solution": "utils/num_parse.py 로 통합",
    "dev_prompt": "trading/trade_store.py 에 TradeStore 클래스를 추가하라",
}


def _payload(obj) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj, ensure_ascii=False)}]}}]}


class AskTest(unittest.TestCase):
    def _run(self, payload, error=None) -> dr.Briefing:
        async def fake_post(body, **kw):
            self.body = body
            return payload, error

        with mock.patch.object(dr, "post_gemini_async", fake_post):
            return asyncio.run(dr._ask({"implemented": "x"}, timeout=1, thinking_level="medium"))

    def test_success(self) -> None:
        b = self._run(_payload(DATA))
        self.assertFalse(b.skipped)
        self.assertEqual(b.data["review_topic"], DATA["review_topic"])
        self.assertIn("recent_proposals", self.body["systemInstruction"]["parts"][0]["text"])
        self.assertEqual(self.body["generationConfig"]["thinkingConfig"], {"thinkingLevel": "medium"})

    def test_missing_field_skips(self) -> None:
        b = self._run(_payload({**DATA, "dev_prompt": ""}))
        self.assertIn("dev_prompt", b.skipped)

    def test_error_skips(self) -> None:
        self.assertIn("AI 호출 실패", self._run(None, "boom").skipped)


class FormatTest(unittest.TestCase):
    def test_two_messages_no_emoji(self) -> None:
        body, dev = dr.format_briefing(dr.Briefing(DATA, model="m", evidence="최근 30일 청산 17건"), datetime(2026, 10, 19, 10, 0))
        self.assertIn("[1] AI-Stock 데일리 시스템 브리핑 (10/19 10:00)", body)
        self.assertIn("* 주제: 청산 사유별 기대값 대시보드", body)
        self.assertIn(" - AI 전문가: AI 관점", body)
        self.assertIn("[개발·운영 개선 제안] (버그 · 개발 효율 · 공통화 · 설정값 분리)", body)
        self.assertIn("* 유형: 공통화", body)
        self.assertIn("* 대상: trading/trade_log.py _abs_int", body)
        self.assertIn("* 해결책: utils/num_parse.py 로 통합", body)
        self.assertNotIn("아키텍처 점검", body)
        self.assertIn("> 근거: 최근 30일 청산 17건", body)
        self.assertTrue(dev.startswith("[즉시 적용 개발 프롬프트]"))
        self.assertIn("```text\ntrading/trade_store.py", dev)
        self.assertTrue(dev.endswith("```"))

    def test_long_prompt_truncated_and_skip(self) -> None:
        _, dev = dr.format_briefing(dr.Briefing({**DATA, "dev_prompt": "x" * 9000}))
        self.assertLess(len(dev), dr.DEV_PROMPT_MAX + 200)
        (only,) = dr.format_briefing(dr.Briefing(skipped="한도 초과", evidence="e"))
        self.assertIn("* SKIP — 한도 초과", only)


class HistoryTest(unittest.TestCase):
    def test_save_and_recent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(dr, "HISTORY_PATH", Path(tmp) / "h.jsonl"):
            dr._save_history(dr.Briefing(DATA, model="m", evidence="근거 요약"))
            row = json.loads(dr.HISTORY_PATH.read_text(encoding="utf-8").strip())
            self.assertEqual(row["version"], 2)
            self.assertEqual(row["developer"], DATA["developer"])
            self.assertEqual(row["trader"], DATA["trader"])
            self.assertEqual(row["dev_prompt"], DATA["dev_prompt"])
            self.assertEqual(row["evidence"], "근거 요약")
            rows = dr.recent_history(14)
        self.assertEqual(rows[0]["review_topic"], DATA["review_topic"])
        self.assertEqual((rows[0]["improve_type"], rows[0]["improve_solution"]), ("공통화", DATA["improve_solution"]))

    def test_old_history_rows_still_read(self) -> None:
        from datetime import date

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(dr, "HISTORY_PATH", Path(tmp) / "h.jsonl"):
            dr.HISTORY_PATH.write_text(
                json.dumps({"date": f"{date.today():%Y-%m-%d}", "review_topic": "t", "arch_solution": "SQLite"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            (row,) = dr.recent_history(14)
        self.assertEqual((row["improve_type"], row["improve_solution"]), ("구조 개선", "SQLite"))

    def test_run_sends_and_saves_only_on_success(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(dr, "HISTORY_PATH", Path(tmp) / "h.jsonl"),
            mock.patch.object(dr, "generate_briefing", return_value=dr.Briefing(DATA, model="m")),
            mock.patch.object(dr, "maybe_auto_fix_from_briefing", return_value=""),
            mock.patch("utils.settings.get_daily_briefing", return_value={"auto_fix": False}),
            mock.patch("utils.runtime_health.collect_runtime_health", return_value={"needs_fix": False, "severity": "ok", "summary": "ok"}),
            mock.patch("telegram.tel_send.send_message") as send,
        ):
            dr.run_daily_briefing()
            self.assertEqual(send.call_count, 2)
            self.assertEqual(len(dr.recent_history(14)), 1)
            with mock.patch.object(dr, "generate_briefing", return_value=dr.Briefing(skipped="x")):
                dr.run_daily_briefing()
            self.assertEqual(len(dr.recent_history(14)), 1)


class ContextTest(unittest.TestCase):
    def test_context_has_real_stats(self) -> None:
        context, evidence = dr.collect_context(30, 14)
        self.assertIn("복기", context["implemented"])
        self.assertIn("closed_trips", context["stats"]["trades"])
        self.assertIn("trade_csv_files", context["stats"]["stores"])
        self.assertIn("최근 30일 청산", evidence)
        facts = context["code_facts"]
        self.assertGreater(facts["scanned_files"], 50)
        self.assertIn("exit_policy", facts["settings_keys"])
        self.assertIn("recent_code_changes", context)
        self.assertIn("pending_code_changes", context)
        self.assertIn("개발 반영 이력", evidence)
        json.dumps(context, ensure_ascii=False)

    def test_prompt_and_schema_are_dev_ops(self) -> None:
        self.assertEqual(dr._RESPONSE_SCHEMA["properties"]["improve_type"]["enum"], list(dr.IMPROVE_TYPES))
        for phrase in ("버그", "공통화", "설정값 분리", "code_facts", "settings_keys", "recent_code_changes", "pending_code_changes"):
            self.assertIn(phrase, dr.SYSTEM_PROMPT)
        self.assertNotIn("arch_problem", dr.SYSTEM_PROMPT)


class CodeAuditTest(unittest.TestCase):
    def test_scan_small_project(self) -> None:
        from utils.code_audit import collect_code_facts

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "trading").mkdir()
            (root / "utils").mkdir()
            (root / "config" / "data").mkdir(parents=True)
            (root / "config" / "data" / "settings-default.json").write_text('{"exit_policy": {}, "auto_buy": {}}', encoding="utf-8")
            helper = "def _abs_int(raw):\n    return abs(int(raw or 0))\n"
            (root / "trading" / "a.py").write_text(
                "MAX_PCT = 20\nLIMITS = (1, 2)\nname = 'x'\n" + helper
                + "def f():\n    try:\n        pass\n    except Exception:\n        pass\n# TODO: 단위 확인\n",
                encoding="utf-8",
            )
            (root / "trading" / "b.py").write_text(helper, encoding="utf-8")
            (root / "utils" / "c.py").write_text("def _abs_int(raw):\n    return raw\n", encoding="utf-8")
            facts = collect_code_facts(root)
        dup = facts["duplicate_helpers"][0]
        self.assertEqual((dup["name"], dup["identical_body"]), ("_abs_int", True))
        self.assertEqual(dup["files"], ["trading/a.py", "trading/b.py", "utils/c.py"])
        self.assertEqual(facts["hardcoded_constants"][0], {"file": "trading/a.py", "count": 2, "examples": ["MAX_PCT", "LIMITS"]})
        self.assertEqual(facts["broad_excepts"], [{"file": "trading/a.py", "count": 1}])
        self.assertEqual(facts["silent_excepts"], ["trading/a.py:9"])
        self.assertEqual(facts["todo_markers"], ["trading/a.py:11 TODO: 단위 확인"])
        self.assertEqual(facts["settings_keys"], ["auto_buy", "exit_policy"])


class CommandTest(unittest.TestCase):
    def test_dispatch_starts_thread(self) -> None:
        import threading

        from telegram.commands.dispatch import dispatch_command

        with mock.patch.object(threading, "Thread") as thread:
            self.assertIn("[점검]", dispatch_command("점검"))
        thread.return_value.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
