"""복기 [일수] — 매매 복기 (청산 건별 손익·전략·청산 사유) + 추천·판단 성과 (종합 점수·대응 액션 5/10/20일).

  복기          최근 30일
  복기 7        최근 7일 (1~365)
로그인 상태면 추천 성과 수익률(signal_log)을 먼저 갱신하고, 청산 건마다 주포 수급(ka10059)을 붙인다.
임시 메시지를 보낸 뒤 완료되면 그 메시지를 결과로 수정.
"""

from __future__ import annotations

import threading

from telegram.tel_send import edit_message, send_message, send_message_get_id
from trading.signal_log import load_signals, update_forward_returns
from trading.trade_review import (
    attach_holding_efficiency,
    attach_smart_money,
    export_latency_dataset,
    format_review_report,
    review_trades,
)
from utils import session

DEFAULT_DAYS = 30
MAX_DAYS = 365
USAGE = "사용법: 복기 [일수] (기본 30일, 최대 365일) — 예: 복기 · 복기 7"


def handle_review(command: str) -> str:
    parts = command.strip().lstrip("/").split()
    if len(parts) > 2 or (len(parts) == 2 and not parts[1].isdigit()):
        return USAGE
    days = int(parts[1]) if len(parts) == 2 else DEFAULT_DAYS
    if not 1 <= days <= MAX_DAYS:
        return USAGE
    host = session.get_host_url() if session.get_token() else None

    def _job() -> None:
        message_id = send_message_get_id(f"[복기] 최근 {days}일 매매·추천 성과 집계 중…")
        try:
            note = "로그인 전이라 수익률 갱신 생략"
            review = review_trades(days)
            if host:
                filled, still = update_forward_returns(host)
                note = f"이번에 수익률 {filled}칸 갱신 · 기간 미도래 {still}건"
                attach_smart_money(review, host)
                attach_holding_efficiency(review, host)
            text = format_review_report(review, load_signals(), returns_note=note)
            export_latency_dataset(review)
        except Exception as exc:
            text = f"[ERR] 복기 실패: {exc}"
        if message_id:
            edit_message(message_id, text)
        else:
            send_message(text)

    threading.Thread(target=_job, name="review", daemon=True).start()
    return ""
