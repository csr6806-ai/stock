"""
recm 성과 기록 — logs/recm/recm_log.csv

recm 실행마다 채점된 모든 종목(순위·항목 점수·진입가·손절/목표)을 한 줄씩 남기고,
recm perf 실행 시 5·10·20거래일 뒤 종가로 수익률을 채운 다음 항목별 예측력을 집계한다.

  수익률 = N거래일 뒤 종가 ÷ 기록 시점 가격(entry) − 1
  IC(정보계수) = 같은 실행 안에서 '항목 점수'와 'N일 수익률'의 순위 상관(Spearman)을
               실행별로 구해 평균. +면 점수가 높을수록 수익이 좋았다는 뜻 (0.05↑ 의미 있음)
"""

from __future__ import annotations

import csv
import threading
import time
from bisect import bisect_right
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable

import pandas as pd

from api.ka10081 import fetch_daily_candles
from trading import recm_scoring

if TYPE_CHECKING:
    from trading.stock_recommender import StockScore

LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "recm" / "recm_log.csv"
HORIZONS = (5, 10, 20)
ITEMS = ("supply", "volume", "chart", "rsi", "stoch", "flow", "ai", "total")
ITEM_LABELS = {
    "supply": "수급",
    "volume": "거래량",
    "chart": "차트",
    "rsi": "RSI",
    "stoch": "스토캐스틱",
    "flow": "심층",
    "ai": "AI",
    "total": "총점",
}
FIELDS = [
    "run_id", "run_date", "run_time", "mode", "cond_seq", "strategy", "rank",
    "code", "name", "market", "regime", "entry", "total", "base_total", "market_adjust",
    "supply", "volume", "chart", "rsi", "stoch", "flow", "flow_total", "ai", "ai_raw", "risk_flags",
    "stop", "target",
] + [f"ret{h}" for h in HORIZONS]
_API_SLEEP_SEC = 0.3
_MIN_ROWS_FOR_IC = 5
_KEY_COLS = ["run_id", "code"]
_lock = threading.Lock()


def append_run(ranked: list[StockScore], cond_seq: str, strategy: str, mode: str) -> int:
    """점수 계산된 종목(순위순)을 기록. 반환: 기록한 행 수."""
    if not ranked:
        return 0
    now = datetime.now()
    run_id = f"{now:%Y%m%d%H%M%S}-{cond_seq}-{strategy}"
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        _migrate_header()
        _append_rows(ranked, run_id, now, cond_seq, strategy, mode)
    return len(ranked)


def _append_rows(ranked: list[StockScore], run_id: str, now: datetime, cond_seq: str, strategy: str, mode: str) -> None:
    new_file = not LOG_PATH.is_file()
    with LOG_PATH.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        if new_file:
            writer.writeheader()
        for rank, s in enumerate(ranked, start=1):
            writer.writerow(
                {
                    "run_id": run_id,
                    "run_date": now.strftime("%Y%m%d"),
                    "run_time": now.strftime("%H:%M"),
                    "mode": mode,
                    "cond_seq": cond_seq,
                    "strategy": strategy,
                    "rank": rank,
                    "code": s.code,
                    "name": s.name,
                    "market": s.market,
                    "regime": s.regime_label,
                    "entry": s.metrics.get("close", ""),
                    "total": s.total,
                    "base_total": s.base_total,
                    "market_adjust": s.market_adjust,
                    "supply": "" if s.chart_only else s.supply,
                    "volume": s.volume,
                    "chart": s.chart,
                    "rsi": s.rsi,
                    "stoch": s.stoch,
                    "flow": "" if s.flow is None else s.flow,
                    "flow_total": "" if s.flow_total is None else s.flow_total,
                    "ai": "" if s.ai is None else s.ai,
                    "ai_raw": "" if s.ai_raw is None else s.ai_raw,
                    "risk_flags": "|".join(s.risk_flags),
                    "stop": s.plan.get("stop", ""),
                    "target": s.plan.get("target", ""),
                }
            )


def _migrate_header() -> None:
    """컬럼이 추가되기 전 형식의 CSV 는 현재 FIELDS 헤더로 다시 쓴다 (없는 칸은 빈 값)."""
    if not LOG_PATH.is_file():
        return
    with LOG_PATH.open(encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f), [])
    if header != FIELDS:
        _write_rows(_read_rows())


def _read_rows() -> list[dict]:
    if not LOG_PATH.is_file():
        return []
    with LOG_PATH.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _write_rows(rows: list[dict]) -> None:
    tmp = LOG_PATH.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(LOG_PATH)


def daily_closes(host: str, code: str, min_rows: int) -> pd.DataFrame:
    """일봉 종가 (date 'YYYYMMDD' 오름차순, close) — 추천·복기 수익률 계산 공용."""
    rows = fetch_daily_candles(host, code, min_rows)
    frame = pd.DataFrame(
        [
            {"date": str(r.get("dt", "")), "close": abs(float(str(r.get("cur_prc") or 0)))}
            for r in rows
            if r.get("dt")
        ]
    )
    if frame.empty:
        return frame
    return frame.drop_duplicates("date").sort_values("date").reset_index(drop=True)


# ---------------------------------------------------------------------------
# N거래일 수익률 갱신 — 메모리(pandas)에서 계산 → 최신 파일에 병합 → 임시 파일 replace 1회 (signal_log 공용)
# ---------------------------------------------------------------------------

RET_COLS = [f"ret{h}" for h in HORIZONS]


def read_frame(path: Path, fields: list[str]) -> pd.DataFrame:
    """CSV → 모든 칸 문자열 DataFrame (빈 칸 ''), 열은 fields 순서로 맞춘다 (없는 열은 '')."""
    if not path.is_file():
        return pd.DataFrame(columns=fields, dtype=str)
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    return df.reindex(columns=fields, fill_value="")


def write_frame(df: pd.DataFrame, path: Path, fields: list[str]) -> None:
    """임시 파일에 한 번에 쓰고 replace (쓰는 중 중단돼도 원본 유지)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    df.to_csv(tmp, index=False, columns=fields, encoding="utf-8-sig")
    tmp.replace(path)


def _to_float(raw) -> float:
    try:
        return float(raw or 0)
    except ValueError:
        return 0.0


def fill_forward_returns(
    df: pd.DataFrame,
    host: str,
    *,
    date_col: str,
    sleep_sec: float = _API_SLEEP_SEC,
    progress: Callable[[str], None] | None = None,
    progress_label: str = "[recm perf] 수익률 갱신",
    progress_every: int = 1,
    log_tag: str = "[recm perf]",
) -> int:
    """df 의 빈 ret5/10/20 을 제자리에서 채운다 (종목당 일봉 1회 · 장중 미완성 일봉 제외). 반환: 채운 칸 수."""
    if df.empty:
        return 0
    pending = df[(df[RET_COLS] == "").any(axis=1)]
    if pending.empty:
        return 0
    oldest = str(pending[date_col].min())
    min_rows = (datetime.now() - datetime.strptime(oldest, "%Y%m%d")).days + max(HORIZONS) + 10
    groups = list(pending.groupby("code", sort=True))
    filled = 0
    for i, (code, group) in enumerate(groups, 1):
        if progress and (i - 1) % progress_every == 0:
            progress(f"{progress_label} {i}/{len(groups)} ({code})")
        try:
            frame = daily_closes(host, code, min_rows)
        except Exception as exc:
            print(f"{log_tag} {code} 일봉 조회 실패: {exc}", flush=True)
            continue
        if frame.empty:
            continue
        dates = frame["date"].astype(str).tolist()
        closes = frame["close"].astype(float).tolist()
        last_partial = recm_scoring.intraday_volume_factor(dates[-1]) < 1.0
        for idx, row in group.iterrows():
            entry = _to_float(row["entry"])
            base = bisect_right(dates, str(row[date_col])) - 1
            if entry <= 0 or base < 0:
                continue
            for h, col in zip(HORIZONS, RET_COLS):
                j = base + h
                if row[col] or j >= len(dates) or (j == len(dates) - 1 and last_partial):
                    continue
                df.at[idx, col] = f"{(closes[j] / entry - 1) * 100:.2f}"
                filled += 1
        time.sleep(sleep_sec)
    return filled


def merge_returns(latest: pd.DataFrame, computed: pd.DataFrame, key_cols: list[str]) -> pd.DataFrame:
    """갱신하는 동안 추가된 행을 잃지 않게, 최신 파일 내용(latest)의 빈 ret 칸에만 계산 결과를 채운다."""
    keys = list(zip(*(latest[c] for c in key_cols)))
    comp_keys = list(zip(*(computed[c] for c in key_cols)))
    out = latest.copy()
    for col in RET_COLS:
        values = dict(zip(comp_keys, computed[col]))
        new = pd.Series([values.get(k, "") for k in keys], index=out.index, dtype=str)
        out[col] = out[col].where(out[col] != "", new)
    return out


def pending_count(df: pd.DataFrame) -> int:
    return int((df[RET_COLS] == "").any(axis=1).sum()) if not df.empty else 0


def update_forward_returns(host: str, progress=None) -> tuple[int, int]:
    """비어 있는 ret5/10/20 을 채운다. 반환: (새로 채운 칸 수, 아직 기간이 안 된 행 수)."""
    with _lock:
        df = read_frame(LOG_PATH, FIELDS)
    filled = fill_forward_returns(df, host, date_col="run_date", progress=progress, sleep_sec=_API_SLEEP_SEC)
    if not filled:
        return 0, pending_count(df)
    with _lock:
        df = merge_returns(read_frame(LOG_PATH, FIELDS), df, _KEY_COLS)
        write_frame(df, LOG_PATH, FIELDS)
    return filled, pending_count(df)


def _spearman(a: pd.Series, b: pd.Series) -> float | None:
    """순위 변환 후 Pearson 상관 = Spearman (scipy 없이)."""
    if a.nunique() < 2 or b.nunique() < 2:
        return None
    value = a.rank().corr(b.rank())
    return float(value) if pd.notna(value) else None


def _mean_ic(df: pd.DataFrame, item: str, ret_col: str, group_col: str = "run_id") -> float | None:
    """그룹(실행)별 Spearman 순위 상관 평균. 그룹당 5행 미만이면 전체를 한 번에 계산."""
    sub = df[[group_col, item, ret_col]].dropna()
    if len(sub) < _MIN_ROWS_FOR_IC:
        return None
    ics = [
        ic
        for _, g in sub.groupby(group_col)
        if len(g) >= _MIN_ROWS_FOR_IC and (ic := _spearman(g[item], g[ret_col])) is not None
    ]
    if ics:
        return sum(ics) / len(ics)
    return _spearman(sub[item], sub[ret_col])


def summarize(df: pd.DataFrame, group_col: str = "run_id", title: str = "") -> str:
    """수익률 컬럼(ret5/10/20)이 채워진 DataFrame → 성과 요약 텍스트."""
    for col in ITEMS + tuple(f"ret{h}" for h in HORIZONS) + ("rank",):
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    lines = [title] if title else []
    for h in HORIZONS:
        ret_col = f"ret{h}"
        sub = df.dropna(subset=[ret_col])
        if sub.empty:
            lines += ["", f"■ {h}거래일 후: 아직 데이터 없음"]
            continue
        n_runs = sub[group_col].nunique()
        lines += ["", f"■ {h}거래일 후 ({n_runs}회 · {len(sub)}종목)"]
        lines.append(f"  전체 평균      {sub[ret_col].mean():+6.2f}%  승률 {(sub[ret_col] > 0).mean() * 100:4.0f}%")
        if "rank" in sub:
            top1 = sub[sub["rank"] == 1]
            top5 = sub[sub["rank"] <= 5]
            if len(top1):
                lines.append(
                    f"  1위 평균       {top1[ret_col].mean():+6.2f}%  승률 {(top1[ret_col] > 0).mean() * 100:4.0f}%  ({len(top1)}건)"
                )
            if len(top5):
                lines.append(f"  상위5 평균     {top5[ret_col].mean():+6.2f}%  ({len(top5)}건)")
        buckets = [(80, 101, "80점↑"), (70, 80, "70~79"), (60, 70, "60~69"), (0, 60, "60 미만")]
        for lo, hi, label in buckets:
            b = sub[(sub["total"] >= lo) & (sub["total"] < hi)]
            if len(b):
                lines.append(f"  총점 {label:<7} {b[ret_col].mean():+6.2f}%  ({len(b)}건)")
        ic_parts = []
        for item in ITEMS:
            if item not in sub:
                continue
            ic = _mean_ic(sub, item, ret_col, group_col)
            if ic is not None:
                ic_parts.append(f"{ITEM_LABELS[item]} {ic:+.2f}")
        if ic_parts:
            lines.append("  IC  " + " · ".join(ic_parts))
    lines += [
        "",
        "※ IC = 점수 순위와 수익률 순위의 상관 (+0.05 이상이면 예측력 있음, 음수면 역효과)",
        "※ 표본이 적으면(수십 건 미만) 우연일 수 있음 — 여러 주 누적 후 판단",
    ]
    return "\n".join(lines)


def performance_report(host: str, progress=None) -> str:
    filled, still = update_forward_returns(host, progress)
    rows = _read_rows()
    if not rows:
        return "기록된 추천 결과가 없습니다. recmchart {조건식번호} 를 먼저 실행하세요."
    df = pd.DataFrame(rows)
    title = (
        f"[recm 성과] 기록 {df['run_id'].nunique()}회 · {len(df)}종목, "
        f"이번에 수익률 {filled}칸 갱신, 기간 미도래 {still}행)"
    )
    return summarize(df, "run_id", title)
