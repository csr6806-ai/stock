"""소스 변경을 GitHub(csr6806-ai/stock, main)에 커밋·푸시 — 프로젝트 루트에서 실행.

  python scripts/git_sync.py                  변경 감지 → 보안 검사 → 자동 메시지로 커밋·푸시 → 텔레그램 알림
  python scripts/git_sync.py "커밋 메시지"     메시지 지정
  python scripts/git_sync.py --status         업로드 대기 파일·미전송 커밋 확인 (커밋 안 함)
  python scripts/git_sync.py --no-push        커밋만
  python scripts/git_sync.py --no-notify      텔레그램 알림 생략
실제 로직: utils/git_sync.py (텔레그램 gitpush 와 공용).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import git_sync  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="GitHub 동기화 (add · commit · push)")
    parser.add_argument("message", nargs="*", help="커밋 메시지 (생략 시 auto: sync source code 날짜시간)")
    parser.add_argument("--status", action="store_true", help="상태만 확인")
    parser.add_argument("--no-push", action="store_true", help="커밋만 하고 push 생략")
    parser.add_argument("--no-notify", action="store_true", help="텔레그램 알림 생략")
    args = parser.parse_args(argv)
    if args.status:
        print(git_sync.status_text())
        return 0
    result = git_sync.sync(" ".join(args.message) or None, notify=not args.no_notify, push=not args.no_push)
    print(result.message)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
