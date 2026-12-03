"""추천·판단 성과 기록 — logs/review/signal_log.csv (복기용).

지금 쓰는 종합 점수(수급·차트·환경·재료)와 매수·매도 판단, 타사 계좌 대응이 실제로 맞았는지 사후 검증하기 위해,
실행마다 종목별 점수·판단·기록 시점 가격을 남기고 5·10·20거래일 뒤 종가로 수익률을 채운다.
  source : recmtotal · watch (recm·analyze) — 종합 점수 기록
           auto_buy · watch_buy  — 매수 판단: 매수 주문 / 매수 스킵(점수 미달·필터 사유는 note) / 매수 실패
           auto_sell · watch_sell — 매도 판단: 매도 대상 / 매도 스킵(점수 미달·목표 달성) / 매도 보류(매매 차단), total = 매도 점수
           real_anal (watch real anal) — 대응 액션 · real_eval (watch real) — 보유 스냅샷 (account · 수익률 pnl_pct · 비중 weight)
  같은 날 같은 출처·종목·계좌·판단은 처음 기록 1건만 남긴다 (하루 여러 번 실행해도 표본이 부풀지 않게).
  time = 기록 시각 HH:MM:SS (예전 기록은 HH:MM) — 복기 [5] 진입 지연 분석이 신호 시각으로 쓴다.
  수익률 = N거래일 뒤 종가 ÷ 기록 시점 가격 − 1 (장중 미완성 일봉은 쓰지 않음, recm_log 와 같은 방식)
쓰기: 새 기록은 파일 끝에 추가(헤더가 현재 형식일 때), 수익률 갱신은 pandas 로 메모리에서 계산한 뒤
     최신 파일 내용에 병합해 임시 파일 replace 1회 (trading/recm_log.fill_forward_returns 공용).
"""

from __future__ import annotations

import csv
import threading
from datetime import datetime
from pathlib import Path

LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "review" / "signal_log.csv"
HORIZONS = (5, 10, 20)
FIELDS = [
    "date", "time", "source", "code", "name", "entry", "total", "supply", "chart", "aux", "action",
    "account", "note", "pnl_pct", "weight",
] + [f"ret{h}" for h in HORIZONS]
SOURCE_LABELS = {
    "recmtotal": "recmtotal", "auto_buy": "auto buy", "watch": "watch", "watch_buy": "watch buy",
    "auto_sell": "auto sell", "watch_sell": "watch sell", "real_anal": "타사 계좌 분석", "real_eval": "타사 계좌 정보",
}
SCORE_SOURCES = ("recmtotal", "auto_buy", "watch", "watch_buy")  # total = 매수 관점 종합 점수
BUY_DECISION_SOURCES = ("auto_buy", "watch_buy")
SELL_DECISION_SOURCES = ("auto_sell", "watch_sell")
ACTION_BUY, ACTION_BUY_SKIP, ACTION_BUY_FAIL = "매수 주문", "매수 스킵", "매수 실패"
ACTION_SELL, ACTION_SELL_SKIP, ACTION_SELL_HOLD = "매도 대상", "매도 스킵", "매도 보류"
ACTION_REAL_HOLD = "보유"
NOTE_BELOW_SCORE = "점수 미달"
_KEY_COLS = ["date", "source", "code", "account", "action"]
_API_SLEEP_SEC = 0.3
_lock = threading.Lock()


def _read(path: Path | None = None) -> list[dict]:
    path = path or LOG_PATH
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _write(rows: list[dict], path: Path | None = None) -> None:
    path = path or LOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def _header_ok(path: Path) -> bool:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return next(csv.reader(f), []) == FIELDS


def _key(row: dict) -> tuple[str, ...]:
    return tuple(str(row.get(c) or "") for c in _KEY_COLS)


def _append(new_rows: list[dict], path: Path | None = None) -> int:
    if not new_rows:
        return 0
    path = path or LOG_PATH
    with _lock:
        rows = _read(path)
        seen = {_key(r) for r in rows}
        added = []
        for r in new_rows:
            key = _key(r)
            if key not in seen and float(r["entry"] or 0) > 0:
                seen.add(key)
                added.append(r)
        if not added:
            return 0
        if rows and _header_ok(path):
            with path.open("a", encoding="utf-8-sig", newline="") as f:
                csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore").writerows(added)
        else:
            _write(rows + added, path)
    return len(added)


def _base_row(source: str, code: str, name: str, entry: float, total: int | None) -> dict:
    now = datetime.now()
    return {
        "date": f"{now:%Y%m%d}", "time": f"{now:%H:%M:%S}", "source": source, "code": code, "name": name,
        "entry": entry, "total": "" if total is None else total, "supply": "", "chart": "", "aux": "", "action": "",
        "account": "", "note": "", "pnl_pct": "", "weight": "",
    }


def _score_row(source: str, item) -> dict:
    """recm_total.TotalItem → 종합 점수 행 (기록 시점 가격 = 채점 일봉 종가)."""
    br = item.score_breakdown()
    row = _base_row(source, item.chart.code, item.chart.name, item.chart.metrics.get("close") or 0, item.total)
    row.update(supply=br.supply_100, chart=br.chart_100, aux=br.aux_100)
    action = getattr(item, "log_action", "") or ""
    note = getattr(item, "log_note", "") or ""
    if action:
        row["action"] = action
    if note:
        row["note"] = note[:120]
    return row


def _logged(source: str, added: int, what: str = "종목") -> int:
    if added:
        print(f"[signal_log] {SOURCE_LABELS.get(source, source)} {added}{what} 기록", flush=True)
    return added


def record_total_items(source: str, items: list) -> int:
    """recm_total.TotalItem 목록 기록 (기록 시점 가격 = 채점 일봉 종가). 실패해도 예외를 던지지 않는다."""
    try:
        return _logged(source, _append([_score_row(source, item) for item in items]))
    except Exception as exc:
        print(f"[signal_log] 기록 실패 ({source}): {exc}", flush=True)
        return 0


def record_buy_decisions(source: str, items: list, candidates: list, min_score: int) -> int:
    """auto buy · watch buy 매수 판단 — 채점한 전 종목(TotalItem)을 판단과 함께 기록.
    candidates(auto_buy.BuyCandidate, 기준 이상만): 주문 접수 → 매수 주문 · 필터 스킵 → 매수 스킵(사유) · 주문 오류 → 매수 실패
    · 배정 전 예산 소진 → 매수 스킵. 후보에 없으면 치명적 악재 또는 점수 미달(기준 N점)."""
    try:
        by_code = {c.code: c for c in candidates}
        rows = []
        for item in items:
            row = _score_row(source, item)
            c = by_code.get(item.chart.code)
            if c is not None and c.ordered:
                row.update(action=ACTION_BUY, note=f"{c.label} {c.qty:,}주")
            elif c is not None and c.error:
                row.update(action=ACTION_BUY_FAIL, note=c.error)
            elif c is not None:
                row.update(action=ACTION_BUY_SKIP, note=c.skip or "예산 소진·미배정")
            elif getattr(item, "news_blocked", False):
                row.update(action=ACTION_BUY_SKIP, note="치명적 악재 (AI 뉴스)")
            else:
                row.update(action=ACTION_BUY_SKIP, note=f"{NOTE_BELOW_SCORE} ({item.total}점 < 기준 {min_score}점)")
            rows.append(row)
        return _logged(source, _append(rows), "종목 매수 판단")
    except Exception as exc:
        print(f"[signal_log] 기록 실패 ({source} 판단): {exc}", flush=True)
        return 0


def record_sell_decisions(source: str, result) -> int:
    """auto sell · watch sell 매도 진단(auto_sell.DiagnosisResult) — 보유 종목마다 판단 기록. total = 매도 점수(위험·익절 중 높은 쪽)."""
    try:
        pending = {}
        for p in result.pending:
            pending.setdefault(p.code, p)
        rows = []
        for h, opp in result.items:
            if opp.error or opp.data_error or opp.price <= 0:
                continue
            row = _base_row(source, h.code, h.name, opp.price, opp.top_score)
            ret = opp.return_pct
            row["pnl_pct"] = f"{ret:.2f}" if ret is not None else ""
            score = f"매도 {opp.top_score}점 (위험 {opp.risk_score} / 익절 {opp.profit_score})"
            if h.code in pending:
                p = pending[h.code]
                row.update(action=ACTION_SELL, note=f"{p.mode} {p.qty:,}주 · {p.sell_type} · {score}")
            elif h.code in result.blocked:
                row.update(action=ACTION_SELL_HOLD, note=f"{result.blocked[h.code]} · {score}")
            elif h.code in result.satisfied:
                row.update(action=ACTION_SELL_SKIP, note=f"누적 목표 달성 · {score}")
            else:
                row.update(action=ACTION_SELL_SKIP, note=f"{NOTE_BELOW_SCORE} ({opp.verdict}) · {score}")
            rows.append(row)
        return _logged(source, _append(rows), "종목 매도 판단")
    except Exception as exc:
        print(f"[signal_log] 기록 실패 ({source} 판단): {exc}", flush=True)
        return 0


def record_external_snapshot(pf) -> int:
    """watch real 계좌 정보(external_account.ExternalPortfolio) — 보유 종목별 현재가·수익률·비중 (하루 첫 조회 1건)."""
    try:
        rows = []
        for p in pf.evaluated:
            row = _base_row("real_eval", p.holding.code, p.holding.name, p.price, None)
            row.update(
                action=ACTION_REAL_HOLD, account=pf.account, pnl_pct=f"{p.return_pct:.2f}", weight=f"{pf.weight_pct(p):.2f}",
                note=f"{p.holding.qty:,}주 · 평단 {round(p.holding.avg_price):,}원",
            )
            rows.append(row)
        return _logged("real_eval", _append(rows), f"종목 ({pf.account})")
    except Exception as exc:
        print(f"[signal_log] 기록 실패 (real_eval): {exc}", flush=True)
        return 0


def record_position_actions(analysis) -> int:
    """position_action.AccountAnalysis 기록 — 가격=현재가, action=대응 액션, note=사유·floor, weight=비중.
    같은 날 같은 액션이라도 점수 변화 ≥ watch_real_log.score_delta_log 이면 action 에 @HHMM 을 붙여 재기록."""
    try:
        from utils.settings import get_watch_real_log

        pf = analysis.portfolio
        account = getattr(pf, "account", "") or ""
        delta_min = int(get_watch_real_log().get("score_delta_log", 5) or 0)
        today = datetime.now().strftime("%Y-%m-%d")
        last_score: dict[str, int] = {}
        if delta_min > 0:
            for old in _read():
                if (
                    old.get("date") == today
                    and old.get("source") == "real_anal"
                    and (old.get("account") or "") == account
                    and old.get("code")
                    and str(old.get("total") or "").strip()
                ):
                    try:
                        last_score[str(old["code"])] = int(float(old["total"]))
                    except ValueError:
                        pass
        rows = []
        now_hm = datetime.now().strftime("%H%M")
        for r in analysis.rows:
            p = r.position
            row = _base_row("real_anal", p.holding.code, p.holding.name, p.price, r.total_score)
            if r.item is not None:
                br = r.item.score_breakdown()
                row.update(supply=br.supply_100, chart=br.chart_100, aux=br.aux_100)
            note_parts = [r.action.reason]
            g = r.missed_guide
            if g is not None and g.final_floor_price:
                note_parts.append(f"floor={g.final_floor_price}")
                if g.rebound_target_price:
                    note_parts.append(f"rebound={g.rebound_target_price}")
            action = r.action.label
            prev = last_score.get(p.holding.code)
            if (
                delta_min > 0
                and prev is not None
                and r.total_score is not None
                and abs(int(r.total_score) - prev) >= delta_min
            ):
                action = f"{action}@{now_hm}"
                note_parts.append(f"score_delta={int(r.total_score) - prev:+d}")
            row.update(
                action=action,
                account=account,
                pnl_pct=f"{p.return_pct:.2f}",
                weight=f"{r.weight_pct:.2f}",
                note=" · ".join(note_parts),
            )
            rows.append(row)
        return _logged("real_anal", _append(rows), "종목 대응")
    except Exception as exc:
        print(f"[signal_log] 기록 실패 (real_anal): {exc}", flush=True)
        return 0


def update_forward_returns(host: str, progress=None, path: Path | None = None) -> tuple[int, int]:
    """비어 있는 ret5/10/20 을 채운다. 반환: (새로 채운 칸 수, 아직 기간이 안 된 행 수).
    파일 읽기 1회 → 메모리 계산 → (채운 칸이 있을 때만) 최신 내용에 병합해 쓰기 1회. 갱신 중 추가된 기록은 유지된다."""
    from trading import recm_log

    path = path or LOG_PATH
    with _lock:
        df = recm_log.read_frame(path, FIELDS)
    filled = recm_log.fill_forward_returns(
        df, host, date_col="date", sleep_sec=_API_SLEEP_SEC, progress=progress,
        progress_label="[복기] 추천 수익률 갱신", progress_every=10, log_tag="[signal_log]",
    )
    if not filled:
        return 0, recm_log.pending_count(df)
    with _lock:
        df = recm_log.merge_returns(recm_log.read_frame(path, FIELDS), df, _KEY_COLS)
        recm_log.write_frame(df, path, FIELDS)
    return filled, recm_log.pending_count(df)


def load_signals(path: Path | None = None) -> list[dict]:
    with _lock:
        return _read(path)
