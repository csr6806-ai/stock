"""한투 일봉 → recm_scoring용 DataFrame."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from kis.kis_account import _int
from kis.kis_quote import inquire_daily_chart


# 기간별시세는 1회 최대 100건·연속조회 불가 → 종료일을 옮겨 가며 나눠 조회한다.
_PAGE_DAYS = 140
_MAX_PAGES = 3


def _parse_rows(payload: dict) -> dict[str, dict]:
    part = payload.get("output2") or []
    if isinstance(part, dict):
        part = [part]
    records: dict[str, dict] = {}
    for row in part:
        if not isinstance(row, dict):
            continue
        dt = str(row.get("stck_bsop_date") or "").strip()
        if len(dt) != 8:
            continue
        close = _int(row.get("stck_clpr"))
        if close <= 0:
            continue
        tv = _int(row.get("acml_tr_pbmn"))
        records[dt] = {
            "date": f"{dt[:4]}-{dt[4:6]}-{dt[6:8]}",
            "open": _int(row.get("stck_oprc")) or close,
            "high": _int(row.get("stck_hgpr")) or close,
            "low": _int(row.get("stck_lwpr")) or close,
            "close": close,
            "volume": _int(row.get("acml_vol")),
            "trade_value": tv // 1_000_000 if tv else 0,
        }
    return records


def load_daily_frame_kis(code: str, *, rows: int = 130) -> pd.DataFrame:
    """최근 rows 거래일 일봉(과거→최신). 상장 기간이 짧으면 있는 만큼만 반환."""
    records: dict[str, dict] = {}
    end = date.today()
    for _ in range(_MAX_PAGES):
        try:
            page = _parse_rows(inquire_daily_chart(code, start=end - timedelta(days=_PAGE_DAYS), end=end))
        except Exception as exc:
            if not records:
                raise
            print(f"[kis-chart] {code} 과거 일봉 추가 조회 실패 — {len(records)}일만 사용: {exc}", flush=True)
            break
        fresh = {k: v for k, v in page.items() if k not in records}
        if not fresh:
            break
        records.update(fresh)
        if len(records) >= rows:
            break
        end = datetime.strptime(min(records), "%Y%m%d").date() - timedelta(days=1)
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame([records[k] for k in sorted(records)])
    return df.tail(rows).reset_index(drop=True)
