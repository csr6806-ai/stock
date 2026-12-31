"""당일 체결 CSV (logs/YYYYMMDD_paper|real.csv) 및 장 마감 정리.

장 중에는 holdings_watch 가 잔고 증감으로 행을 추가한다 (가격 = 감지 시점 현재가).
잔고 비교는 mkhr 장 시간에만 돌고 재시작하면 기준을 새로 잡아, 그 사이 체결(재시작 중·장 시간 외 매도 등)은 빠진다.
그래서 장 마감 정리와 `log sync` 때 ka10076(당일 체결) 기준으로 당일 CSV 를 다시 쓴다:
  주문번호별 체결 수량·가중평균 체결가, 전략은 기존 행(같은 종목·구분·수량)에서 이어받고,
  남은주식수량은 현재 잔고에서 역산. 다시 쓰기 전 원본은 .csv.bak 으로 한 번 보관한다.
종목코드는 맨 끝 열 (exit_policy.holding_since 가 열 위치로 읽어 앞 7열 순서는 유지). 예전 형식 파일은 첫 기록 때 헤더를 늘린다.
"""

from __future__ import annotations

import csv
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from utils.account import get_trading_mode_label
from utils.formatters import abs_int, normalize_stk_cd
from utils.trade_log_paths import (
    existing_logs_for_day,
    log_csv_path,
    log_dir,
    mode_file_tag,
    mode_label_from_tag,
)
from utils.trade_strategy import current_strategy

_CSV_HEADER = (
    "체결시간",
    "종목명",
    "매수매도",
    "가격",
    "수량",
    "전략",
    "남은주식수량",
    "종목코드",
)

_lock = threading.Lock()
_header_checked: set[Path] = set()
_finalized_keys: set[str] = set()
_day_totals: dict[str, dict[str, int]] = {}

_expected: deque["_ExpectedOrder"] = deque()


@dataclass
class _ExpectedOrder:
    stk_cd: str
    side: str
    strategy: str
    qty: int | None


@dataclass(frozen=True)
class HoldingFill:
    stk_cd: str
    stk_nm: str
    side: str
    qty: int
    remaining_qty: int


def _today_key() -> str:
    return datetime.now().strftime("%Y%m%d")


def _totals_key(day: str, tag: str) -> str:
    return f"{day}_{tag}"


def register_order(
    stk_cd: str,
    side: str,
    strategy: str | None = None,
    qty: int | None = None,
    *,
    reason: str = "",
    stk_nm: str = "",
    scores: dict | None = None,
) -> None:
    """주문 접수 직후 호출 — 이후 보유 diff 체결 시 전략 매칭.
    reason·scores(trade_journal.score_columns, 종합 점수 구성 항목)는 복기용 근거 기록(trade_journal)에 남긴다."""
    from trading.trade_journal import record_order_reason

    code = normalize_stk_cd(stk_cd)
    if not code:
        return
    side_norm = "buy" if side in ("buy", "매수") else "sell"
    name = (strategy or current_strategy()).strip() or "telegram"
    with _lock:
        _expected.append(_ExpectedOrder(code, side_norm, name, qty))
    record_order_reason(code, side_norm, qty, name, reason, stk_nm, scores=scores)


def forget_expected_order(stk_cd: str, side: str, qty: int | None = None) -> None:
    """주문이 실패하면 미리 등록한 전략 매칭을 지운다."""
    code = normalize_stk_cd(stk_cd)
    if not code:
        return
    side_norm = "buy" if side in ("buy", "매수") else "sell"
    with _lock:
        for idx in range(len(_expected) - 1, -1, -1):
            item = _expected[idx]
            if item.stk_cd != code or item.side != side_norm:
                continue
            if qty is not None and item.qty not in (None, qty):
                continue
            del _expected[idx]
            return
    from trading.portfolio_manager import invalidate_portfolio

    invalidate_portfolio()


def _resolve_strategy(stk_cd: str, side_kr: str, fill_qty: int) -> str:
    code = normalize_stk_cd(stk_cd)
    side_norm = "buy" if side_kr == "매수" else "sell"
    with _lock:
        fallback = None
        for idx, item in enumerate(_expected):
            if item.stk_cd != code or item.side != side_norm:
                continue
            if item.qty is None or item.qty == fill_qty or item.qty > fill_qty:
                strategy = item.strategy
                if item.qty is None or item.qty <= fill_qty:
                    del _expected[idx]
                else:
                    item.qty -= fill_qty
                return strategy
            if fallback is None:
                fallback = idx
        if fallback is not None:
            item = _expected[fallback]
            strategy = item.strategy
            del _expected[fallback]
            return strategy
    return "미상"


def _ensure_csv(path: Path) -> None:
    """헤더 있는 CSV 보장. 종목코드 열이 없는 예전 형식이면 빈 칸을 붙여 한 번 다시 쓴다. _lock 안에서 호출."""
    log_dir().mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerow(_CSV_HEADER)
        _header_checked.add(path)
        return
    if path in _header_checked:
        return
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.reader(f) if r]
    if rows and tuple(rows[0]) != _CSV_HEADER:
        width = len(_CSV_HEADER)
        body = [r if r[0].startswith("#") else r + [""] * (width - len(r)) for r in rows[1:]]
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(_CSV_HEADER)
            writer.writerows(body)
        tmp.replace(path)
    _header_checked.add(path)


def _fetch_price(host: str, stk_cd: str) -> int:
    from api.ka10001 import fn_ka10001

    try:
        info = fn_ka10001(host, stk_cd)
    except Exception:
        return 0
    if info.get("return_code") not in (0, "0", None):
        return 0
    raw = str(info.get("cur_prc", "")).replace(",", "").lstrip("+-").strip()
    try:
        return int(float(raw))
    except ValueError:
        return 0


def _add_day_total(side_kr: str, amount: int, day: str, tag: str) -> None:
    bucket = _day_totals.setdefault(_totals_key(day, tag), {"buy": 0, "sell": 0})
    if side_kr == "매수":
        bucket["buy"] = int(bucket["buy"]) + amount
    else:
        bucket["sell"] = int(bucket["sell"]) + amount


def record_fill_from_holdings(fill: HoldingFill) -> None:
    from utils import session

    host = session.get_host_url()
    price = _fetch_price(host, fill.stk_cd) if host else 0
    strategy = _resolve_strategy(fill.stk_cd, fill.side, fill.qty)
    tag = mode_file_tag()
    mode_label = get_trading_mode_label()
    day = _today_key()
    executed_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    amount = price * fill.qty
    _add_day_total(fill.side, amount, day, tag)

    path = log_csv_path(day)
    row = [
        executed_at,
        fill.stk_nm,
        fill.side,
        price,
        fill.qty,
        strategy,
        fill.remaining_qty,
        normalize_stk_cd(fill.stk_cd),
    ]
    with _lock:
        _ensure_csv(path)
        with path.open("a", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerow(row)

    print(
        f"[trade_log][{mode_label}] {path.name} {executed_at} {fill.side} "
        f"{fill.stk_nm}({fill.stk_cd}) {fill.qty}주 @ {price:,}원 · "
        f"{strategy} · 잔고 {fill.remaining_qty}주",
        flush=True,
    )


def _read_csv_turnover(path: Path) -> tuple[int, int]:
    if not path.is_file():
        return 0, 0
    buy_total = 0
    sell_total = 0
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row or str(row.get("체결시간", "")).startswith("#"):
                continue
            side = (row.get("매수매도") or "").strip()
            try:
                price = int(float(str(row.get("가격", "0")).replace(",", "")))
                qty = int(float(str(row.get("수량", "0")).replace(",", "")))
            except ValueError:
                continue
            amt = price * qty
            if side == "매수":
                buy_total += amt
            elif side == "매도":
                sell_total += amt
    return buy_total, sell_total


@dataclass(frozen=True)
class _Execution:
    time: str  # HH:MM:SS (주문시간)
    ord_no: str
    stk_cd: str
    stk_nm: str
    side: str  # 매수 / 매도
    qty: int
    price: int  # 체결 가중평균가


@dataclass(frozen=True)
class SyncResult:
    path: Path
    rows: int
    added: int  # 기존 CSV 에 없던 체결 (누락 보정)
    buy_total: int
    sell_total: int
    note: str = ""


def _fetch_executions(host: str) -> list[_Execution] | None:
    """ka10076 당일 체결 → 주문번호별 합산 (취소·미체결 제외). 조회 실패 시 None."""
    from api.ka10076 import fn_ka10076
    from utils.order_session import is_mock

    try:
        res = fn_ka10076(host, sell_tp="0", stex_tp="1" if is_mock() else "0")
    except Exception as exc:
        print(f"[trade_log] 당일 체결(ka10076) 조회 오류: {exc}", flush=True)
        return None
    if res.get("return_code") not in (0, "0", None):
        print(f"[trade_log] 당일 체결 조회 실패: {res.get('return_msg')}", flush=True)
        return None
    groups: dict[str, dict] = {}
    for r in res.get("cntr") or []:
        qty = abs_int(r.get("cntr_qty"))
        kind = str(r.get("io_tp_nm") or "").strip().lstrip("+-")
        if qty <= 0 or "취소" in kind or not kind.startswith(("매수", "매도")):
            continue
        ord_no = str(r.get("ord_no") or "").strip()
        tm = str(r.get("ord_tm") or "").strip().zfill(6)
        g = groups.setdefault(ord_no, {
            "time": f"{tm[:2]}:{tm[2:4]}:{tm[4:6]}",
            "stk_cd": normalize_stk_cd(str(r.get("stk_cd") or "")),
            "stk_nm": str(r.get("stk_nm") or "").strip(),
            "side": kind[:2],
            "qty": 0,
            "amount": 0,
        })
        g["qty"] += qty
        g["amount"] += qty * abs_int(r.get("cntr_pric"))
    execs = [
        _Execution(g["time"], no, g["stk_cd"], g["stk_nm"], g["side"], g["qty"], round(g["amount"] / g["qty"]))
        for no, g in groups.items()
    ]
    return sorted(execs, key=lambda e: (e.time, e.ord_no))


def _journal_strategy(
    day: str,
    stk_cd: str,
    side_kr: str,
    clock: str,
    journal_rows: list[dict],
    used: set[int],
) -> str:
    """미상 체결에 같은 종목·구분의 주문 기록 전략을 붙인다."""
    code = normalize_stk_cd(stk_cd)
    side = "buy" if side_kr == "매수" else "sell"
    day_text = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    best_idx = None
    best_gap = None
    for idx, row in enumerate(journal_rows):
        if idx in used:
            continue
        if normalize_stk_cd(str(row.get("코드") or "")) != code:
            continue
        if str(row.get("구분") or "").strip() != side:
            continue
        stamp = str(row.get("일시") or "")
        if not stamp.startswith(day_text):
            continue
        strategy = str(row.get("전략") or "").strip()
        if not strategy or strategy == "미상":
            continue
        journal_clock = stamp[11:19] if len(stamp) >= 19 else ""
        if not journal_clock or journal_clock > clock:
            # 주문 기록이 체결보다 조금 늦어도 같은 초 안이면 허용
            if not journal_clock or journal_clock[:5] != clock[:5]:
                continue
        gap = abs(_clock_seconds(journal_clock) - _clock_seconds(clock))
        if best_gap is None or gap < best_gap:
            best_gap = gap
            best_idx = idx
    if best_idx is None or best_gap is None or best_gap > 180:
        return ""
    used.add(best_idx)
    return str(journal_rows[best_idx].get("전략") or "").strip()


def _clock_seconds(clock: str) -> int:
    try:
        hh, mm, ss = (int(part) for part in clock.split(":"))
        return hh * 3600 + mm * 60 + ss
    except (TypeError, ValueError):
        return 0


def _read_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if r and not str(r.get("체결시간", "")).startswith("#")]


def _remaining_after(execs: list[_Execution], held: dict[str, int] | None) -> list[str]:
    """체결마다 직후 보유 수량 — 현재 잔고에서 최근 체결부터 거꾸로 되돌려 계산. 잔고 조회 실패면 빈칸."""
    if held is None:
        return [""] * len(execs)
    rem = dict(held)
    out = [""] * len(execs)
    for idx in range(len(execs) - 1, -1, -1):
        e = execs[idx]
        qty = rem.get(e.stk_cd, 0)
        out[idx] = str(max(qty, 0))
        rem[e.stk_cd] = qty - e.qty if e.side == "매수" else qty + e.qty
    return out


def sync_day_log(host: str) -> SyncResult | None:
    """현재 로그인 계좌의 당일 CSV 를 ka10076 체결 기준으로 다시 쓴다. 체결 조회 실패면 None (파일 그대로)."""
    from trading.portfolio_manager import get_portfolio

    day, tag = _today_key(), mode_file_tag()
    path = log_csv_path(day)
    from utils.krx_calendar import krx_closed_reason

    closed = krx_closed_reason(datetime.now())
    if closed:
        buy, sell = _read_csv_turnover(path)
        note = f"{closed} — 키움 당일 체결 조회가 직전 거래일 체결을 돌려줘 동기화하지 않음"
        return SyncResult(path, len(_read_rows(path)), 0, buy, sell, note)
    execs = _fetch_executions(host)
    if execs is None:
        return None
    old = _read_rows(path)
    if not execs:
        note = "키움 당일 체결 0건 — 기존 CSV 유지" if old else "당일 체결 없음"
        buy, sell = _read_csv_turnover(path)
        return SyncResult(path, len(old), 0, buy, sell, note)

    try:
        held = {code: p.qty for code, p in get_portfolio(host, refresh=True).positions.items()}
    except Exception as exc:
        print(f"[trade_log] 잔고 조회 실패 (남은주식수량 빈칸): {exc}", flush=True)
        held = None

    pool = [(r.get("종목명", "").strip(), r.get("매수매도", "").strip(), abs_int(r.get("수량")), r.get("전략", "")) for r in old]
    try:
        from trading.trade_journal import load_journal

        journal_rows = load_journal()
    except Exception:
        journal_rows = []
    used_journal: set[int] = set()
    rows, added = [], 0
    for e, remaining in zip(execs, _remaining_after(execs, held)):
        match = next((i for i, p in enumerate(pool) if p[:3] == (e.stk_nm, e.side, e.qty)), None)
        if match is None:
            match = next(
                (
                    i
                    for i, p in enumerate(pool)
                    if p[:2] == (e.stk_nm, e.side) and p[3] and p[3] != "미상"
                ),
                None,
            )
        if match is None:
            match = next((i for i, p in enumerate(pool) if p[:2] == (e.stk_nm, e.side)), None)
        if match is None:
            strategy = "체결보정"
            added += 1
        else:
            strategy = pool.pop(match)[3] or "미상"
        if strategy in ("", "미상"):
            recovered = _journal_strategy(day, e.stk_cd, e.side, e.time, journal_rows, used_journal)
            if recovered:
                strategy = recovered
        rows.append(
            [f"{day[:4]}-{day[4:6]}-{day[6:]} {e.time}", e.stk_nm, e.side, e.price, e.qty, strategy, remaining, e.stk_cd]
        )

    with _lock:
        backup = path.with_suffix(".csv.bak")
        if path.is_file() and not backup.exists():
            backup.write_bytes(path.read_bytes())
        log_dir().mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(_CSV_HEADER)
            writer.writerows(rows)
        buy = sum(e.price * e.qty for e in execs if e.side == "매수")
        sell = sum(e.price * e.qty for e in execs if e.side == "매도")
        _day_totals[_totals_key(day, tag)] = {"buy": buy, "sell": sell}
        _finalized_keys.discard(f"{day}_{tag}")
    print(f"[trade_log] {path.name} 체결 내역 동기화: {len(rows)}건 (누락 보정 {added}건)", flush=True)
    return SyncResult(path, len(rows), added, buy, sell)


def _fetch_account_day_pnl() -> tuple[int | None, float | None, int]:
    """당일 실현손익(원, 수수료·세금 차감 후)·손익률(%)·매도금액 — ka10074. 실패 시 (None, None, 0)."""
    from trading.realized_pnl import fetch_realized_pnl
    from utils import session

    host = session.get_host_url()
    if not host or not session.get_token():
        return None, None, 0
    pnl = fetch_realized_pnl(host, days=0)
    if pnl is None:
        return None, None, 0
    return round(pnl.today), round(pnl.today_rate, 2), round(pnl.today_sell)


def _file_tag(path: Path, day: str) -> str:
    if path.name == f"{day}.csv":
        return "legacy"
    prefix = f"{day}_"
    if path.name.startswith(prefix) and path.name.endswith(".csv"):
        return path.stem[len(prefix) :]
    return "unknown"


def _finalize_one_file(path: Path, day: str, force: bool) -> tuple[str, int, int] | None:
    tag = _file_tag(path, day)
    fin_key = f"{day}_{tag}"
    with _lock:
        if fin_key in _finalized_keys and not force:
            return None
        _finalized_keys.add(fin_key)

    buy_csv, sell_csv = _read_csv_turnover(path)
    mem = _day_totals.get(_totals_key(day, tag), {})
    buy_total = max(buy_csv, int(mem.get("buy") or 0))
    sell_total = max(sell_csv, int(mem.get("sell") or 0))

    if tag in ("paper", "real"):
        mode_label = mode_label_from_tag(tag)
    else:
        mode_label = "legacy"

    pnl_lines = []
    if tag == mode_file_tag():
        pnl_amt, pnl_rate, pnl_sell = _fetch_account_day_pnl()
        if sell_total == 0 and pnl_sell > 0:
            sell_total = pnl_sell  # 체결 행이 빠졌어도 계좌 실현손익(ka10074)의 매도금액으로 보정
            pnl_lines.append("# 총매도금액 출처,ka10074 계좌 실현손익 (CSV 매도 행 누락)")
        if pnl_amt is not None:
            pnl_lines.append(f"# 당일실현손익(계좌),{pnl_amt}")
        if pnl_rate is not None:
            pnl_lines.append(f"# 당일실현손익률(계좌),{pnl_rate}")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"# --- 장마감정리 {now} · {mode_label} ---",
        f"# 총매수금액,{buy_total}",
        f"# 총매도금액,{sell_total}",
        *pnl_lines,
    ]

    log_dir().mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8-sig", newline="") as f:
        for line in lines:
            f.write(line + "\n")

    return mode_label, buy_total, sell_total


def finalize_day_and_report(force: bool = False, *, sync: bool = True) -> str | None:
    """장 마감 후 (현재 계좌 CSV 를 ka10076 체결로 동기화한 뒤) CSV에 정리 블록 추가 및 텔레그램용 문구 반환."""
    from utils import session

    day = _today_key()
    synced = None
    host = session.get_host_url()
    if sync and host and session.get_token():
        synced = sync_day_log(host)
    paths = existing_logs_for_day(day)
    if not paths:
        return None

    summaries: list[tuple[str, int, int, str]] = []
    for path in paths:
        result = _finalize_one_file(path, day, force)
        if result is None:
            continue
        mode_label, buy_total, sell_total = result
        summaries.append((mode_label, buy_total, sell_total, path.name))

    if not summaries:
        return None

    current_mode = get_trading_mode_label()
    pnl_amt, pnl_rate, _ = _fetch_account_day_pnl()

    msg_lines = [f"당일 매매 정리 ({day})", ""]
    for mode_label, buy_total, sell_total, fname in summaries:
        msg_lines.append(f"[{mode_label}] logs/{fname}")
        msg_lines.append(f"  매수: {buy_total:,}원 / 매도: {sell_total:,}원")
        msg_lines.append("")
    if synced is not None and synced.added:
        msg_lines += [f"키움 당일 체결 기준으로 누락 {synced.added}건을 CSV 에 보정했습니다.", ""]
    if pnl_amt is not None:
        msg_lines.append(f"당일 실현손익(계좌·{current_mode}): {pnl_amt:+,}원 (수수료·세금 차감)")
    if pnl_rate is not None:
        msg_lines.append(f"당일 실현손익률(계좌·{current_mode}): {pnl_rate:+.2f}%")

    text = "\n".join(msg_lines)
    print(f"[trade_log] 장마감 정리 기록\n{text}", flush=True)
    return text
