"""
recm 백테스트 — recm bt {조건식번호} [최대종목수] [pullback|trend]

현재 조건검색 종목의 과거 약 1년 일봉·수급을 받아, 5거래일마다 '그날까지의 데이터만으로'
규칙 5개 항목(수급·거래량·차트·RSI·스토캐스틱)을 채점하고 이후 5·10·20거래일
세후 수익률·MFE/MAE·가상 손절을 측정한다.
AI·시장 국면 보정은 과거 시점 재현이 어려워 제외 (총점 = 5개 항목 합계 ÷ 25 × 100).

  날짜별로 종목들의 점수 순위와 수익률 순위의 상관(IC)을 구해 평균 → 항목별 예측력
  10일 IC가 +인 항목만 IC 비율로 가중치 제안 (표본 부족 시 생략)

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
_COST_FALLBACK_PCT = 0.25


def _bt_cfg() -> dict:
    try:
        from utils.settings import get_recm_backtest_settings

        return get_recm_backtest_settings()
    except Exception:
        return {
            "apply_trade_costs": True,
            "include_slippage": True,
            "stop_loss_pct": -5.0,
            "min_bucket_samples": 5,
            "min_ic_samples": 15,
        }


def _series_or_close(window: pd.DataFrame, col: str) -> pd.Series:
    if col in window.columns:
        s = pd.to_numeric(window[col], errors="coerce")
        if s.notna().any():
            return s
    return pd.to_numeric(window["close"], errors="coerce")


def _net_horizon_return(entry_px: float, exit_px: float, *, cfg: dict) -> float:
    """세후(±슬리피지) 또는 세전 수익률 %."""
    apply_costs = bool(cfg.get("apply_trade_costs", True))
    include_slip = bool(cfg.get("include_slippage", True))
    if not apply_costs:
        return (exit_px / entry_px - 1.0) * 100.0
    try:
        from utils.trade_costs import get_trade_costs, net_return_pct

        net = float(net_return_pct(entry_px, exit_px))
        if include_slip:
            slip = float(get_trade_costs().get("slippage_pct", 0.0) or 0.0)
            net -= slip
        return net
    except Exception:
        gross = (exit_px / entry_px - 1.0) * 100.0
        return gross - _COST_FALLBACK_PCT


def backtest_stock(
    code: str,
    name: str,
    daily: pd.DataFrame,
    supply: pd.DataFrame,
    strategy: str,
    *,
    cfg: dict | None = None,
) -> list[dict]:
    """한 종목의 평가 시점별 점수·세후 선행 수익률·MFE/MAE·가상손절 행 목록."""
    cfg = cfg or _bt_cfg()
    try:
        stop_pct = float(cfg.get("stop_loss_pct", -5.0))
    except (TypeError, ValueError):
        stop_pct = -5.0

    rows: list[dict] = []
    if len(daily) <= BT_WARMUP_ROWS + BT_STEP_DAYS:
        return rows
    close = daily["close"].astype(float).reset_index(drop=True)
    daily_i = daily.reset_index(drop=True)
    last = len(daily_i) - 1
    for i in range(last - BT_STEP_DAYS, BT_WARMUP_ROWS - 1, -BT_STEP_DAYS):
        hist = daily_i.iloc[: i + 1]
        as_of = str(hist["date"].iloc[-1])
        sup = supply[supply["date"] <= as_of].tail(60)
        if len(sup) < BT_MIN_SUPPLY_ROWS or exclusion_reason(hist, {}, name):
            continue
        entry_px = float(close.iloc[i])
        if entry_px <= 0:
            continue
        scores = score_all(hist, sup, strategy)
        row: dict = {"date": as_of, "code": code, "name": name, "close": entry_px}
        for attr in _RULE_ITEMS:
            row[attr] = scores[attr][0]
        row["total"] = round(sum(row[a] for a in _RULE_ITEMS) * 100 / (5 * len(_RULE_ITEMS)))
        for h in HORIZONS:
            if i + h > last:
                row[f"ret{h}"] = None
                row[f"mfe{h}"] = None
                row[f"mae{h}"] = None
                row[f"stopped{h}"] = False
                continue
            window = daily_i.iloc[i + 1 : i + h + 1]
            highs = _series_or_close(window, "high")
            lows = _series_or_close(window, "low")
            max_high = float(highs.max())
            min_low = float(lows.min())
            mfe = round((max_high / entry_px - 1.0) * 100.0, 2)
            mae = round((min_low / entry_px - 1.0) * 100.0, 2)
            stopped = bool(stop_pct < 0 and mae <= stop_pct)
            if stopped:
                raw_exit = entry_px * (1.0 + stop_pct / 100.0)
            else:
                raw_exit = float(close.iloc[i + h])
            net_ret = _net_horizon_return(entry_px, raw_exit, cfg=cfg)
            row[f"ret{h}"] = round(net_ret, 2)
            row[f"mfe{h}"] = mfe
            row[f"mae{h}"] = mae
            row[f"stopped{h}"] = stopped
        rows.append(row)
    return rows


def _add_rank(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values(["date", "total", "supply", "chart", "volume"], ascending=[True, False, False, False, False])
    df["rank"] = df.groupby("date").cumcount() + 1
    return df


def weight_suggestion(df: pd.DataFrame, horizon: int = 10, *, cfg: dict | None = None) -> str:
    cfg = cfg or _bt_cfg()
    try:
        min_ic = max(1, int(cfg.get("min_ic_samples", 15)))
    except (TypeError, ValueError):
        min_ic = 15
    ret_col = f"ret{horizon}"
    sub = df.dropna(subset=[ret_col])
    if len(sub) < min_ic:
        return f"[가중치 제안] ({horizon}일) — 표본 부족으로 가중치 제안 생략 (n={len(sub)} < {min_ic})"
    ics = {a: _mean_ic(sub, a, ret_col, "date") for a in _RULE_ITEMS}
    positive = {a: v for a, v in ics.items() if v is not None and v > 0}
    lines = [f"[가중치 제안] ({horizon}일 IC 기준, 현재는 5개 항목 동일 20%)"]
    if not positive:
        lines.append("  IC가 +인 항목이 없어 제안 불가 — 조건식·전략 자체를 재검토하세요.")
        return "\n".join(lines)
    total_ic = sum(positive.values())
    # IC 비율 → 합=1.00 정규화 (반올림 잔차는 최대 가중치에 보정)
    raw = {a: v / total_ic for a, v in positive.items()}
    pcts = {a: round(w * 100) for a, w in raw.items()}
    drift = 100 - sum(pcts.values())
    if drift != 0:
        top = max(pcts, key=lambda k: (pcts[k], raw[k]))
        pcts[top] += drift
    parts = [
        f"{ITEM_LABELS[a]} {pcts[a]}%"
        for a, _ in sorted(positive.items(), key=lambda x: -x[1])
    ]
    lines.append("  " + " · ".join(parts))
    weak = [ITEM_LABELS[a] for a, v in ics.items() if v is not None and v <= 0]
    if weak:
        lines.append(f"  역효과·무효(IC≤0): {', '.join(weak)} → 기준 재검토 또는 제외 고려")
    return "\n".join(lines)


_EXPECTANCY_BANDS = ((70, 80, "70~79점"), (80, 90, "80~89점"), (90, 101, "90+점"))


def expectancy_by_score(df: pd.DataFrame, horizon: int = 10, *, cfg: dict | None = None) -> str:
    """총점 구간별 세후 기대값·MFE/MAE·손절률. 소표본 과적합 가드."""
    cfg = cfg or _bt_cfg()
    try:
        min_n = max(1, int(cfg.get("min_bucket_samples", 5)))
    except (TypeError, ValueError):
        min_n = 5
    ret_col = f"ret{horizon}"
    mfe_col = f"mfe{horizon}"
    mae_col = f"mae{horizon}"
    stop_col = f"stopped{horizon}"
    if ret_col not in df.columns or "total" not in df.columns:
        return f"[스코어 구간 기대값] ({horizon}일) — 수익률/총점 열 없음"
    sub = df.dropna(subset=[ret_col, "total"])
    lines = [f"[스코어 구간 기대값] ({horizon}일 세후 수익률 기준)"]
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
        avg_mfe = float(bucket[mfe_col].astype(float).mean()) if mfe_col in bucket.columns else float("nan")
        avg_mae = float(bucket[mae_col].astype(float).mean()) if mae_col in bucket.columns else float("nan")
        if stop_col in bucket.columns:
            stop_rate = float(bucket[stop_col].astype(bool).mean() * 100.0)
        else:
            stop_rate = 0.0
        mfe_s = f"{avg_mfe:.2f}%" if avg_mfe == avg_mfe else "-"
        mae_s = f"{avg_mae:.2f}%" if avg_mae == avg_mae else "-"
        if n < min_n:
            hint = " (표본 부족 - 참고용)"
        elif exp < 0:
            hint = " (세후 기대값 음수 - 진입 하한 상향 권고)"
        else:
            hint = ""
        lines.append(
            f"  - {label} (n={n}): 승률 {win_p * 100:.0f}% / 기대값 {exp:+.2f}%"
            f" / 평균MFE {mfe_s} / 평균MAE {mae_s} / 손절률 {stop_rate:.0f}%{hint}"
        )
    return "\n".join(lines)


def format_backtest_header(
    *,
    strategy: str,
    horizon: int = 10,
    cfg: dict | None = None,
) -> str:
    """텔레그램용 세후 백테스트 헤더 블록."""
    from trading.report_format import SEP

    cfg = cfg or _bt_cfg()
    try:
        stop = float(cfg.get("stop_loss_pct", -5.0))
    except (TypeError, ValueError):
        stop = -5.0
    stop_txt = f"{stop:g}%" if stop < 0 else "비활성"
    cost_txt = "세후(수수료·거래세·슬리피지 차감)" if cfg.get("apply_trade_costs", True) else "세전"
    return "\n".join(
        [
            SEP,
            f"[1] 조건검색 세후 백테스트 ({STRATEGIES.get(strategy, strategy)} / {horizon}일)",
            f"* 비용/손절 기준: {cost_txt} / 가상 손절 {stop_txt}",
        ]
    )


def run_backtest(
    host: str,
    cond_seq: str,
    *,
    max_stocks: int = 20,
    strategy: str = "pullback",
    on_status: Callable[[str], None] | None = None,
) -> str:
    from trading.report_format import SEP
    from utils.condition_names import condition_label

    cfg = _bt_cfg()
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
            stock_rows = backtest_stock(code, name, daily, supply, strategy, cfg=cfg)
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

    horizon = 10
    header = format_backtest_header(strategy=strategy, horizon=horizon, cfg=cfg)
    title = (
        f"[1] recm 백테스트 — {condition_label(cond_seq)} · {STRATEGIES.get(strategy, strategy)} 전략\n"
        f"{len(stocks)}종목 · {df['date'].nunique()}시점({BT_STEP_DAYS}거래일 간격) · {len(df)}건"
        + (f" · 실패 {len(failed)}종목" if failed else "")
        + "\n※ AI·시장 보정 제외, 총점 = 규칙 5개 항목 기준 / 세후·가상손절 반영 / 현재 편입 종목 대상(생존 편향)"
    )
    exp = expectancy_by_score(df, horizon, cfg=cfg)
    score_lines = "\n".join(ln for ln in exp.splitlines()[1:] if ln.strip())
    return "\n\n".join(
        [
            header,
            f"* 점수 구간별 성과:\n{score_lines}",
            f"> 주의: 현재 조건검색 편입 종목 기준(생존 편향 존재)\n{SEP}",
            summarize(df, "date", title),
            weight_suggestion(df, horizon, cfg=cfg),
            f"> 결과 파일: {out_path.name}",
        ]
    )
