"""
조건검색 실시간(ka10173) 예제 — LOGIN → CNSRLST → CNSRREQ.

  python example/ka10173.py --seq 0 --paper
  python example/ka10173.py --seq 0 --paper --stex K
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.au10001 import fn_au10001
from config.config import (
    paper_app_key,
    paper_app_secret,
    paper_host_url,
    paper_socket_url,
    real_app_key,
    real_app_secret,
    real_host_url,
    real_socket_url,
)
from realtime.condition_search_client import run_condition_search
from utils.settings import get_jggs_stex_tp


def fetch_access_token(*, paper: bool) -> str:
    host = paper_host_url if paper else real_host_url
    appkey = paper_app_key if paper else real_app_key
    secret = paper_app_secret if paper else real_app_secret
    if not appkey or not secret:
        raise RuntimeError("config/config.py appkey/secret 또는 --token 사용")
    body = fn_au10001(host, appkey, secret)
    token = body.get("token") or body.get("access_token")
    if not token:
        raise RuntimeError(f"토큰 발급 실패: {body}")
    return str(token)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ka10173 조건검색 실시간 예제")
    parser.add_argument("--seq", default="0", help="CNSRLST 조건식 일련번호")
    parser.add_argument("--paper", action="store_true", help="모의투자")
    parser.add_argument("--real", action="store_true", help="실전투자")
    parser.add_argument("--token", default="", help="Access Token")
    parser.add_argument(
        "--stex",
        default="",
        choices=("K", "A"),
        help="K=KRX, A=통합 (기본: settings jggs_stex_tp)",
    )
    return parser.parse_args()


async def main() -> None:
    args = parse_args()
    paper = True
    if args.real:
        paper = False
    elif args.paper:
        paper = True

    socket_base = paper_socket_url if paper else real_socket_url
    token = args.token.strip() or fetch_access_token(paper=paper)
    stex_tp = args.stex or get_jggs_stex_tp()

    print(
        f"모드: {'모의' if paper else '실전'}, seq={args.seq}, stex_tp={stex_tp}",
        flush=True,
    )

    stop = threading.Event()

    def on_code(cond_seq: str, stk_cd: str, event: str) -> None:
        print(f"[{event}] 조건식 {cond_seq} | {stk_cd}", flush=True)

    await run_condition_search(
        socket_base,
        token,
        [args.seq],
        stop,
        on_code=on_code,
        stex_tp=stex_tp,
        log_send=True,
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n종료", flush=True)
