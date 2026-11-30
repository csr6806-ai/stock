"""KIS 미러 명령 순차 스모크 (네트워크·config 필요).

  python scripts/kis_mirror_smoke.py
  python scripts/kis_mirror_smoke.py --live
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from telegram.commands.kis_bridge import dispatch_kis_mirror

_STEPS = [
    "status",
    "login paper",
    "status",
    "r",
    "srch 005930",
    "price 005930",
    "flow 005930",
    "anal 005930",
    "help",
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="kis live 005930 포함 (장중)")
    args = parser.parse_args()
    steps = list(_STEPS)
    if args.live:
        steps.insert(7, "live 005930")
    failed = 0
    for step in steps:
        print(f"\n=== kis {step} ===")
        try:
            out = dispatch_kis_mirror(step)
        except Exception as exc:
            print(f"EXCEPTION: {exc}")
            failed += 1
            continue
        preview = (out or "")[:500]
        print(preview + ("…" if out and len(out) > 500 else ""))
        if out and ("한투 로그인 실패" in out or "한투 조회 실패" in out or "한투 주문 실패" in out):
            failed += 1
    print(f"\nDone. steps={len(steps)} failed_hints={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())