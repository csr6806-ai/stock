"""텔레그램 안내 문구 정합성·한글 표기."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from telegram.commands.auto_cmd import _normalize_auto_command, handle_auto
from telegram.commands.buy import _BUY_QTY_TICK, handle_buy
from telegram.commands.help_cmd import full_help, handle_help
from telegram.i18n_ko import badge, localize_message, regime, term

ROOT = Path(__file__).resolve().parent.parent


def _user_lines(path: Path) -> str:
    """명령 입력 키워드·정규식 줄은 제외하고 사용자 출력 후보만 모은다."""
    kept = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or stripped.startswith('r"^') or stripped.startswith("r'^"):
            continue
        if "tick(틱)" in stripped or "tick {" in stripped or " tick " in stripped:
            # 입력 키워드 tick 은 유지
            stripped = (
                stripped.replace("tick(틱)", "틱")
                .replace("tick=틱", "틱")
                .replace("tick {", "틱 {")
                .replace(" tick ", " 틱 ")
            )
        kept.append(stripped)
    return "\n".join(kept)


class TelegramKoreanAuditTest(unittest.TestCase):
    def test_i18n_known_and_fallback(self) -> None:
        self.assertEqual(badge("ERR"), "[오류]")
        self.assertEqual(badge("[BLOCK]"), "[차단]")
        self.assertEqual(badge("ADD"), "[추가매수]")
        self.assertEqual(badge("WATCH"), "[관찰]")
        self.assertEqual(regime("Panic"), "패닉장")
        self.assertEqual(regime("Bear"), "약세장")
        self.assertEqual(regime("Bull"), "상승장")
        self.assertEqual(term("PRUNE"), "정리 후보")
        self.assertEqual(badge("NOT_A_CODE"), "NOT_A_CODE")
        self.assertEqual(regime("sideways", fallback="기타 국면"), "기타 국면")
        self.assertEqual(term("unknown-term", fallback="기타"), "기타")
        localized = localize_message("[ERR] Auto Buy 거부 · Panic · PRUNE")
        self.assertIn("[오류]", localized)
        self.assertIn("자동매수", localized)
        self.assertIn("패닉장", localized)
        self.assertIn("정리 후보", localized)
        self.assertNotIn("[ERR]", localized)
        self.assertIn("panic mode", localize_message("panic mode block"))

    def test_help_lists_missing_auto_subcommands(self) -> None:
        text = full_help()
        self.assertIn("auto trade", text)
        self.assertIn("auto guard", text)
        self.assertIn("auto purge", text)
        self.assertIn("D+2 추정예수금", text)
        self.assertIn("최대 7회", text)
        self.assertNotIn("confirm_sec", text)
        self.assertNotIn("PRUNE", text)
        self.assertNotIn("[BLOCK]", text)
        topic = handle_help(["auto"])
        self.assertIn("auto trade", topic)
        self.assertIn("auto guard", topic)
        self.assertIn("auto purge", topic)

    def test_priority_files_have_no_leftover_english_badges(self) -> None:
        forbidden = ("[ERR]", "[BLOCK]", "Auto Buy", "PRUNE")
        for rel in (
            "telegram/commands/help_cmd.py",
            "telegram/commands/auto_cmd.py",
            "telegram/commands/buy.py",
        ):
            blob = _user_lines(ROOT / rel)
            for token in forbidden:
                self.assertNotIn(token, blob, f"{rel} still has {token}")
            self.assertIsNone(
                re.search(r"(?<![A-Za-z_])tick(?![A-Za-z_])", blob),
                f"{rel} still has English tick in user text",
            )

    def test_command_keywords_still_parse(self) -> None:
        self.assertEqual(_normalize_auto_command("/auto buy"), "auto buy")
        self.assertEqual(_normalize_auto_command("autobuy"), "auto buy")
        self.assertIsNotNone(_BUY_QTY_TICK.match("buy 삼성전자 1 tick 10"))
        from unittest import mock

        with mock.patch("telegram.commands.buy.session.get_host_url", return_value="http://x"):
            usage = handle_buy("buy")
        self.assertIn("tick", usage)
        self.assertIn("max", usage)
        panic_help = handle_help(["panic"])
        self.assertIn("panic mode", panic_help)
        score_help = handle_help(["setparam"])
        self.assertIn("setparam", score_help)
        # 하위 명령 키는 그대로다
        self.assertIn("사용법", handle_auto("auto unknown-subcommand"))


if __name__ == "__main__":
    unittest.main()
