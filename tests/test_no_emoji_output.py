"""Design Language 재발 방지 — 텔레그램으로 나갈 수 있는 소스 문자열 리터럴에 이모지가 없어야 한다.
docstring·주석은 출력되지 않으므로 검사하지 않는다.  python -m unittest tests.test_no_emoji_output"""

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("api", "trading", "telegram", "utils", "realtime", "overseas", "config")
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u23E9-\u23FA\u231A\u231B\uFE0F]")
# (파일, 문자열) — 이모지를 걸러내는 정규식처럼 출력이 아닌 의도적 사용만
ALLOWED = {
    ("trading/portfolio_advisor.py", "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]"),
}


def _docstring_ids(tree: ast.AST) -> set[int]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                out.add(id(first.value))
    return out


def emoji_literals(root: Path = ROOT) -> list[str]:
    """이모지가 든 문자열 리터럴 위치 '파일:줄: 내용'."""
    hits = []
    files = [root / "main.py", *(p for d in SCAN_DIRS for p in (root / d).rglob("*.py"))]
    for path in files:
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = _docstring_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docs
                and EMOJI.search(node.value)
                and (rel, node.value) not in ALLOWED
            ):
                hits.append(f"{rel}:{node.lineno}: {node.value.strip()[:60]!r}")
    return sorted(hits)


class NoEmojiOutputTest(unittest.TestCase):
    def test_no_emoji_in_output_strings(self) -> None:
        hits = emoji_literals()
        self.assertEqual(hits, [], "이모지 대신 [1]·*·-·> · [OK]/[ERR] 텍스트를 쓰세요:\n" + "\n".join(hits))

    def test_detector_catches_fstring_and_ignores_docstring(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "trading").mkdir()
            (root / "trading" / "x.py").write_text(
                '"""문서 ✅ 는 허용"""\n'
                "def f(n):\n"
                '    """함수 문서 🔍 도 허용"""\n'
                '    return f"⏳ {n}건 대기"\n',
                encoding="utf-8",
            )
            hits = emoji_literals(root)
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].startswith("trading/x.py:4:"))


if __name__ == "__main__":
    unittest.main()
