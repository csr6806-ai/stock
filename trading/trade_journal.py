"""주문 근거 기록 — logs/journal/order_journal.csv (복기용).

주문 접수 시점(trade_log.register_order)마다 '왜 샀나/왜 팔았나'를 이 파일에 따로 남긴다.
  일시 · 모드(paper/real) · 코드 · 종목명 · 구분(buy/sell) · 수량 · 전략 태그 · 사유(종합 점수·청산 사유 등)
  · 종합 + 종합 점수 구성 6개 항목(수급·차트·섹터·시황·유동성·재료, 각 0~100) — 점수 기반 진입(auto buy·watch buy)만 채움
복기(trading/trade_review.py)는 체결 CSV 의 매수·매도 행에 같은 종목코드·구분의 직전 기록을 붙여 진입·청산 근거로 쓴다.
"""

from __future__ import annotations

import csv
import threading
from datetime import datetime
from pathlib import Path

JOURNAL_PATH = Path(__file__).resolve().parent.parent / "logs" / "journal" / "order_journal.csv"
SCORE_FIELDS = ("수급", "차트", "섹터", "시황", "유동성", "재료")
TOTAL_FIELD = "종합"
FIELDS = ["일시", "모드", "코드", "종목명", "구분", "수량", "전략", "사유", TOTAL_FIELD, *SCORE_FIELDS]
_lock = threading.Lock()
_header_checked: set[Path] = set()

STRATEGY_LABELS = {
    "auto_buy": "auto buy",
    "watch_buy": "watch buy",
    "panic_buy": "패닉 추매",
    "auto_stop": "자동 청산",
    "auto_stop_followup": "자동 청산 후속",
    "auto_sell": "매도 진단 승인",
    "stls_익절": "스탑로스 익절",
    "stls_손절": "스탑로스 손절",
    "trst": "트레일링 스탑",
    "ddcrs": "데드크로스",
    "gdcrs": "골든크로스",
    "jggs": "조건검색 편입",
    "telegram": "수동 주문",
    "미상": "미상",
}


def strategy_label(tag: str) -> str:
    return STRATEGY_LABELS.get(tag, tag or "미상")


def score_columns(breakdown) -> dict[str, int]:
    """trading.total_score.TotalScoreBreakdown → 주문 근거 점수 칸 {종합, 수급, 차트, 섹터, 시황, 유동성, 재료}."""
    if breakdown is None:
        return {}
    return {
        TOTAL_FIELD: breakdown.total,
        "수급": breakdown.supply_100,
        "차트": breakdown.chart_100,
        "섹터": breakdown.sector_100,
        "시황": breakdown.market_100,
        "유동성": breakdown.liquidity_100,
        "재료": breakdown.event_100,
    }


def _migrate_header(path: Path) -> None:
    """점수 칸이 생기기 전 형식이면 현재 FIELDS 헤더로 한 번 다시 쓴다 (없는 칸은 빈 값). _lock 안에서 호출."""
    if path in _header_checked or not path.is_file():
        return
    with path.open(encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f), [])
    if header != FIELDS:
        rows = load_journal(path)
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore", restval="")
            writer.writeheader()
            writer.writerows(rows)
        tmp.replace(path)
    _header_checked.add(path)


def record_order_reason(
    code: str,
    side: str,
    qty: int | None,
    strategy: str,
    reason: str = "",
    name: str = "",
    *,
    mode: str = "",
    scores: dict | None = None,
) -> None:
    """주문 접수 1건 기록. scores = score_columns(종합 점수 분해). 실패해도 주문 흐름을 막지 않는다."""
    try:
        if not mode:
            from utils.trade_log_paths import mode_file_tag

            mode = mode_file_tag()
        if not name:
            from utils.stock_lookup import lookup_stock_name

            name = lookup_stock_name(code)
        row = {
            "일시": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "모드": mode,
            "코드": code,
            "종목명": name,
            "구분": side,
            "수량": qty if qty is not None else "",
            "전략": strategy,
            "사유": reason,
            **{k: (scores or {}).get(k, "") for k in (TOTAL_FIELD, *SCORE_FIELDS)},
        }
        with _lock:
            JOURNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
            _migrate_header(JOURNAL_PATH)
            new = not JOURNAL_PATH.is_file()
            with JOURNAL_PATH.open("a", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=FIELDS)
                if new:
                    writer.writeheader()
                writer.writerow(row)
    except Exception as exc:
        print(f"[trade_journal] 주문 근거 기록 실패: {exc}", flush=True)


def load_journal(path: Path | None = None) -> list[dict]:
    path = path or JOURNAL_PATH
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))
