"""
recm 백테스트 — recm bt {조건식번호} [최대종목수] [pullback|trend]

현재 조건검색 종목의 과거 약 1년 일봉·수급을 받아, 5거래일마다 '그날까지의 데이터만으로'
규칙 5개 항목(수급·거래량·차트·RSI·스토캐스틱)을 채점하고 이후 5·10·20거래일 수익률을 측정한다.
AI·시장 국면 보정은 과거 시점 재현이 어려워 제외 (총점 = 5개 항목 합계 ÷ 25 × 100).

  날짜별로 종목들의 점수 순위와 수익률 순위의 상관(IC)을 구해 평균 → 항목별 예측력
  10일 IC가 +인 항목만 IC 비율로 가중치 제안

주의: 대상이 '지금' 조건식에 걸린 종목이라 생존 편향이 있다 (과거 편입 종목 전체가 아님).
결과 CSV: logs/recm/bt_{조건식}_{전략}_{시각}.csv
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime

import pandas as pd

from api.ka10172 import fetch_condition_stocks
from trading.recm_log import HORIZONS, ITEM_LABELS, LOG_PATH, _mean_ic, summarize
from trading.recm_scoring import STRATEGIES, exclusion_reason, score_all
from trading.stock_recommender import API_SLEEP_SEC, load_daily_frame, load_supply_frame

BT_DAILY_ROWS = 400
BT_SUPPLY_ROWS = 330
BT_STEP_DAYS = 5
# MA120·60일 수급 창이 채워진 뒤부터 평가
BT_WARMUP_ROWS = 130
BT_MIN_SUPPLY_ROWS = 20
_RULE_ITEMS = ("supply", "volume", "chart", "rsi", "stoch")


def backtest_stock(code: str, name: str, daily: pd.DataFrame, supply: pd.DataFrame, strategy: str) -> list[dict]:
    """한 종목의 평가 시점별 점수·선행 수익률 행 목록. 평가 시점은 최신일에서 5거래일 간격으로 역산."""
    rows: list[dict] = []
    if len(daily) <= BT_WARMUP_ROWS + BT_STEP_DAYS:
        return rows
    close = daily["close"].astype(float).reset_index(drop=True)
    last = len(daily) - 1
    for i in range(last - BT_STEP_DAYS, BT_WARMUP_ROWS - 1, -BT_STEP_DAYS):
        hist = daily.iloc[: i + 1]
        as_of = str(hist["date"].iloc[-1])
        sup = supply[supply["date"] <= as_of].tail(60)
        if len(sup) < BT_MIN_SUPPLY_ROWS or exclusion_reason(hist, {}, name):
            continue
        scores = score_all(hist, sup, strategy)
        row = {"date": as_of, "code": code, "name": name, "close": float(close.iloc[i])}
        for attr in _RULE_ITEMS:
            row[attr] = scores[attr][0]
        row["total"] = round(sum(row[a] for a in _RULE_ITEMS) * 100 / (5 * len(_RULE_ITEMS)))
        for h in HORIZONS:
            row[f"ret{h}"] = (
                round((float(close.iloc[i + h]) / float(close.iloc[i]) - 1) * 100, 2)
                if i + h <= last
                else None
            )
        rows.append(row)
    return rows


def _add_rank(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values(["date", "total", "supply", "chart", "volume"], ascending=[True, False, False, False, False])
    df["rank"] = df.groupby("date").cumcount() + 1
    return df


def weight_suggestion(df: pd.DataFrame, horizon: int = 10) -> str:
    ret_col = f"ret{horizon}"
    sub = df.dropna(subset=[ret_col])
    ics = {a: _mean_ic(sub, a, ret_col, "date") for a in _RULE_ITEMS}
    positive = {a: v for a, v in ics.items() if v is not None and v > 0}
    lines = [f"[가중치 제안] ({horizon}일 IC 기준, 현재는 5개 항목 동일 20%)"]
    if not positive:
        lines.append("  IC가 +인 항목이 없어 제안 불가 — 조건식·전략 자체를 재검토하세요.")
        return "\n".join(lines)
    total_ic = sum(positive.values())
    parts = [f"{ITEM_LABELS[a]} {v / total_ic * 100:.0f}%" for a, v in sorted(positive.items(), key=lambda x: -x[1])]
    lines.append("  " + " · ".join(parts))
    weak = [ITEM_LABELS[a] for a, v in ics.items() if v is not None and v <= 0]
    if weak:
        lines.append(f"  역효과·무효(IC≤0): {', '.join(weak)} → 기준 재검토 또는 제외 고려")
    return "\n".join(lines)


_EXPECTANCY_BANDS = ((70, 80, "70~79점"), (80, 90, "80~89점"), (90, 101, "90+점"))


def expectancy_by_score(df: pd.DataFrame, horizon: int = 10) -> str:
    """총점 구간별 기대값(승률×평균수익 − 패율×|평균손실|). 0건 폴백."""
    ret_col = f"ret{horizon}"
    if ret_col not in df.columns or "total" not in df.columns:
        return f"[스코어 구간 기대값] ({horizon}일) — 수익률/총점 열 없음"
    sub = df.dropna(subset=[ret_col, "total"])
    lines = [f"[스코어 구간 기대값] ({horizon}일 수익률 기준)"]
    if sub.empty:
        lines.append("  표본 0 — 기대값 산출 불가 (폴백)")
        return "\n".join(lines)
    for lo, hi, label in _EXPECTANCY_BANDS:
        bucket = sub[(sub["total"] >= lo) & (sub["total"] < hi)]
        if bucket.empty:
            lines.append(f"  - {label}: - (표본 0 · 폴백)")
            continue
        rets = bucket[ret_col].astype(float)
        wins = rets[rets > 0]
        losses = rets[rets <= 0]
        n = len(rets)
        win_p = len(wins) / n
        loss_p = 1.0 - win_p
        avg_win = float(wins.mean()) if len(wins) else 0.0
        avg_loss = abs(float(losses.mean())) if len(losses) else 0.0
        exp = win_p * avg_win - loss_p * avg_loss
        hint = " (진입 하한 상향 권고)" if exp < 0 else ""
        lines.append(f"  - {label}: {exp:+.2f}%{hint} · n={n} · 승률 {win_p * 100:.0f}%")
    return "\n".join(lines)


def run_backtest(
    host: str,
    cond_seq: str,
    *,
    max_stocks: int = 20,
    strategy: str = "pullback",
    on_status: Callable[[str], None] | None = None,
) -> str:
    from utils.condition_names import condition_label

    stocks = fetch_condition_stocks(cond_seq)[:max_stocks]
    if not stocks:
        return f"{condition_label(cond_seq)} 검색 결과 종목이 없습니다."
    rows: list[dict] = []
    failed: list[str] = []
    for idx, (code, name) in enumerate(stocks, start=1):
        try:
            daily = load_daily_frame(host, code, BT_DAILY_ROWS)
            time.sleep(API_SLEEP_SEC)
            supply = load_supply_frame(host, code, BT_SUPPLY_ROWS)
            stock_rows = backtest_stock(code, name, daily, supply, strategy)
            rows += stock_rows
            print(f"[recm bt] ({idx}/{len(stocks)}) {name}({code}) 평가 {len(stock_rows)}시점", flush=True)
        except Exception as exc:
            failed.append(f"{name}({code})")
            print(f"[recm bt] ({idx}/{len(stocks)}) {name}({code}) 실패: {exc}", flush=True)
        if on_status and idx % 5 == 0 and idx < len(stocks):
            on_status(f"[recm bt] {idx}/{len(stocks)} 종목 처리")
        time.sleep(API_SLEEP_SEC)

    if not rows:
        return "백테스트할 데이터가 부족합니다 (일봉 130일 이상·수급 20일 이상 필요)."
    df = _add_rank(pd.DataFrame(rows))
    out_path = LOG_PATH.parent / f"bt_{cond_seq}_{strategy}_{datetime.now():%Y%m%d%H%M%S}.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_path, index=False, encoding="utf-8-sig")

    title = (
        f"[1] recm 백테스트 — {condition_label(cond_seq)} · {STRATEGIES.get(strategy, strategy)} 전략\n"
        f"{len(stocks)}종목 · {df['date'].nunique()}시점({BT_STEP_DAYS}거래일 간격) · {len(df)}건"
        + (f" · 실패 {len(failed)}종목" if failed else "")
        + "\n※ AI·시장 보정 제외, 총점 = 규칙 5개 항목 기준 / 현재 편입 종목 대상(생존 편향)"
    )
    return "\n\n".join(
        [
            summarize(df, "date", title),
            weight_suggestion(df),
            expectancy_by_score(df),
            f"> 결과 파일: {out_path.name}",
        ]
    )
