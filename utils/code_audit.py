"""프로젝트 소스 정적 점검 — 데일리 브리핑의 [개발·운영 개선] 근거 (코드를 실행하지 않고 AST·텍스트만 읽는다).

  duplicate_helpers  : 같은 이름의 최상위 함수가 여러 파일에 있음 → 공통화 후보 (identical = 본문까지 같음)
                       모듈 변수 하나를 그대로 돌려주는 상태 조회(`def is_running(): return _running`)는 모듈마다
                       자기 상태를 읽는 것이라 제외
  hardcoded_constants: 모듈 최상위 대문자 숫자 상수가 많은 파일 → settings.json 으로 뺄 후보
  settings_keys      : config/data/settings-default.json 최상위 키 (이미 설정으로 바꿀 수 있는 것)
  broad_excepts      : 'except Exception' 개수가 많은 파일 → 오류를 삼켜 버그가 숨을 수 있는 곳
  silent_excepts     : except 블록이 pass 만 있는 곳 (파일:줄)
  todo_markers       : TODO·FIXME·XXX·HACK 주석 (파일:줄 내용)
  large_modules      : 줄 수 상위 파일 → 분리 후보
"""

from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("api", "trading", "telegram", "utils", "realtime", "overseas")
TOP_N = 10
_TODO = re.compile(r"#.*\b(TODO|FIXME|XXX|HACK)\b(.*)")
_IGNORE_FUNCS = {"main", "__init__", "__getattr__", "run", "handle"}


def _files(root: Path) -> list[Path]:
    out: list[Path] = []
    for d in SCAN_DIRS:
        out += [p for p in (root / d).rglob("*.py") if "__pycache__" not in p.parts]
    return sorted(out)


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _is_number(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
    if isinstance(node, ast.UnaryOp):
        return _is_number(node.operand)
    if isinstance(node, (ast.Tuple, ast.List)):
        return bool(node.elts) and all(_is_number(e) for e in node.elts)
    return False


def _is_state_getter(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """인자 없이 본문이 `return 이름` 한 줄 (모듈 전역 상태 조회) — 공통화 대상 아님."""
    a = node.args
    no_args = not (a.posonlyargs or a.args or a.vararg or a.kwonlyargs or a.kwarg)
    return no_args and len(node.body) == 1 and isinstance(node.body[0], ast.Return) and isinstance(node.body[0].value, ast.Name)


def collect_code_facts(root: Path | None = None) -> dict:
    root = root or ROOT
    funcs: dict[str, list[tuple[str, str]]] = defaultdict(list)  # 이름 → [(파일, 본문 덤프)]
    constants: dict[str, list[str]] = {}
    broad: dict[str, int] = {}
    silent: list[str] = []
    todos: list[str] = []
    sizes: list[tuple[int, str]] = []
    for path in _files(root):
        rel = _rel(path, root)
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        lines = text.splitlines()
        sizes.append((len(lines), rel))
        names: list[str] = []
        for node in tree.body:
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name not in _IGNORE_FUNCS
                and not _is_state_getter(node)
            ):
                body = ast.dump(ast.Module(body=node.body, type_ignores=[]), annotate_fields=False)
                funcs[node.name].append((rel, body))
            elif isinstance(node, ast.Assign) and _is_number(node.value):
                names += [t.id for t in node.targets if isinstance(t, ast.Name) and t.id.lstrip("_").isupper()]
        if names:
            constants[rel] = names
        count = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                if node.type is None or (isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException")):
                    count += 1
                if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    silent.append(f"{rel}:{node.lineno}")
        if count:
            broad[rel] = count
        for no, line in enumerate(lines, 1):
            m = _TODO.search(line) if path.resolve() != Path(__file__).resolve() else None
            if m:
                todos.append(f"{rel}:{no} {m.group(1)}{m.group(2)[:80]}")

    dups = []
    for name, defs in funcs.items():
        files = sorted({f for f, _ in defs})
        if len(files) < 2:
            continue
        identical = len({b for _, b in defs}) < len(defs)
        dups.append({"name": name, "files": files, "identical_body": identical})
    dups.sort(key=lambda d: (not d["identical_body"], -len(d["files"]), d["name"]))

    try:
        settings_keys = sorted(json.loads((root / "config" / "data" / "settings-default.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        settings_keys = []

    return {
        "duplicate_helpers": dups[:TOP_N],
        "hardcoded_constants": [
            {"file": f, "count": len(n), "examples": n[:8]}
            for f, n in sorted(constants.items(), key=lambda kv: -len(kv[1]))[:TOP_N]
        ],
        "settings_keys": settings_keys,
        "broad_excepts": [{"file": f, "count": c} for f, c in sorted(broad.items(), key=lambda kv: -kv[1])[:TOP_N]],
        "silent_excepts": silent[:TOP_N],
        "todo_markers": todos[:TOP_N],
        "large_modules": [{"file": f, "lines": n} for n, f in sorted(sizes, reverse=True)[:8]],
        "scanned_files": len(sizes),
    }
