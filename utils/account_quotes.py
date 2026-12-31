"""키움 계좌 보유 시세 스냅샷 — 봇이 kt00004 조회 때 저장하고 대시보드는 읽기만 한다."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from utils.formatters import abs_int
from utils.kt00004_fields import holding_pl_rt, holdings_rows, pick_field
from utils.stock_blacklist import normalize_stk_cd

ROOT = Path(__file__).resolve().parent.parent
QUOTES_PATH = ROOT / "config" / "data" / "account_quotes.json"


def _parse_rate(value: object) -> float | None:
    text = str(value or "").replace(",", "").replace("%", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def save_account_quotes(result: dict, path: Path | None = None) -> None:
    """kt00004 응답에서 종목별 현재가·평단·수익률을 저장한다."""
    items: dict[str, dict] = {}
    for row in holdings_rows(result if isinstance(result, dict) else {}):
        if not isinstance(row, dict):
            continue
        code = normalize_stk_cd(str(row.get("stk_cd") or ""))
        if not code:
            continue
        cur = abs_int(row.get("cur_prc"))
        avg = abs_int(row.get("avg_prc") or row.get("buy_uv"))
        qty = abs_int(row.get("rmnd_qty"))
        rate = _parse_rate(holding_pl_rt(row))
        if rate is None and avg > 0 and cur > 0:
            rate = (cur - avg) / avg * 100.0
        items[code] = {
            "name": str(row.get("stk_nm") or "").strip(),
            "qty": qty,
            "avg_prc": avg,
            "cur_prc": cur,
            "pl_rt": None if rate is None else round(rate, 2),
            "pl_amt": pick_field(row, "pl_amt", "evltv_prft", "evlt_prft"),
        }
    target = path or QUOTES_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"as_of": datetime.now().isoformat(timespec="seconds"), "items": items}
    fd, tmp_name = tempfile.mkstemp(prefix=f"{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def refresh_account_quotes() -> None:
    """로그인 직후처럼 장이 닫혀 있어도 계좌 시세를 한 번 저장한다."""
    from api.kt00004 import fn_kt00004
    from utils import session
    from utils.account import get_api_account_number

    host = session.get_host_url()
    if not host or not session.get_token():
        return
    result = fn_kt00004(host, get_api_account_number())
    if isinstance(result, dict):
        save_account_quotes(result)


def load_account_quotes(path: Path | None = None) -> dict[str, dict]:
    target = path or QUOTES_PATH
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, dict):
        return {}
    out: dict[str, dict] = {}
    for code, row in items.items():
        if isinstance(row, dict):
            out[str(code)] = row
    return out
