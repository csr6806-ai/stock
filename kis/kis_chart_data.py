"""한투 일봉 → recm_scoring용 DataFrame."""

from __future__ import annotations

import pandas as pd

from kis.kis_account import _int
from kis.kis_quote import inquire_daily_chart


def load_daily_frame_kis(code: str, *, rows: int = 130) -> pd.DataFrame:
    payload = inquire_daily_chart(code)
    part = payload.get("output2") or []
    if isinstance(part, dict):
        part = [part]
    records: list[dict] = []
    for row in part:
        if not isinstance(row, dict):
            continue
        dt = str(row.get("stck_bsop_date") or "").strip()
        if len(dt) != 8:
            continue
        close = _int(row.get("stck_clpr"))
        if close <= 0:
            continue
        vol = _int(row.get("acml_vol"))
        tv = _int(row.get("acml_tr_pbmn"))
        records.append(
            {
                "date": f"{dt[:4]}-{dt[4:6]}-{dt[6:8]}",
                "open": _int(row.get("stck_oprc")) or close,
                "high": _int(row.get("stck_hgpr")) or close,
                "low": _int(row.get("stck_lwpr")) or close,
                "close": close,
                "volume": vol,
                "trade_value": tv // 1_000_000 if tv else 0,
            }
        )
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    df = df.sort_values("date").tail(rows).reset_index(drop=True)
    return df