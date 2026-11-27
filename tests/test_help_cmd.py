"""help [{명령}]  python -m unittest tests.test_help_cmd"""

import unittest

from telegram.commands.help_cmd import full_help, handle_help


class HelpCmdTest(unittest.TestCase):
    def test_full_help(self) -> None:
        out = handle_help([])
        self.assertIn("[1] AI-Stock", out)
        self.assertEqual(out, full_help())

    def test_topic_sched(self) -> None:
        out = handle_help(["sched"])
        self.assertIn("help sched", out)
        self.assertIn("sched set", out)
        self.assertIn("sched list", out)

    def test_topic_korean(self) -> None:
        out = handle_help(["스케줄"])
        self.assertIn("sched", out)

    def test_unknown(self) -> None:
        out = handle_help(["not_a_command_xyz"])
        self.assertIn("찾을 수 없음", out)


if __name__ == "__main__":
    unittest.main()