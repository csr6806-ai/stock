"""타사 계좌(한투 등) 수동 보유 잔고 — 등록·병합·실시간 평가. 키움 메인 계좌와 완전히 분리된 저장소.

  저장: config/data/external_accounts.json
    {
      "version": 1,
      "accounts": {
        "한투": {
          "broker": "한국투자증권",
          "updated_at": "2026-10-17T22:50:00",
          "holdings": [
            {"code": "005930", "name": "삼성전자", "qty": 182, "avg_price": 55722.0, "opened_at": "2026-10-01"}
          ]
        }
      }
    }
  같은 종목 매수분(lot)은 수량 합산 + 매입평균단가 거래량 가중평균으로 한 줄로 병합한다.
    평단 = Σ(수량 × 단가) / Σ수량
  평가는 키움 ka10001 현재가(watchlist_manager.quote_items 재사용)로 하며, 주문·자동매매에는 쓰지 않는다.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from trading.watchlist_manager import WatchItem, quote_items
from utils.stock_blacklist import normalize_stk_cd

_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "external_accounts.json"
_lock = threading.RLock()
_NUM = re.compile(r"^[+-]?[\d,]+(\.\d+)?$")


@dataclass
class Lot:
    """매수분 1건 (병합 전) — code 가 비어 있으면 name 으로 코드를 찾는다."""

    name: str
    qty: int
    avg_price: float
    code: str = ""


@dataclass
class Holding:
    code: str
    name: str
    qty: int
    avg_price: float
    opened_at: str = ""  # YYYY-MM-DD — 최초 등록일 (정체 보유 WR6)

    @property
    def cost(self) -> float:
        return self.avg_price * self.qty


def today_opened_at() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def holding_days(holding: Holding, *, today: str | None = None, business_days: bool | None = None) -> int | None:
    """opened_at 기준 보유 일수(당일=0). 없으면 None.

    WR14: position_action.stagnant_business_days 이면 영업일(주말 제외).
    """
    raw = (getattr(holding, "opened_at", "") or "").strip()[:10]
    if not raw:
        return None
    if business_days is None:
        try:
            from utils.settings import get_position_action

            business_days = bool(get_position_action().get("stagnant_business_days", True))
        except Exception:
            business_days = True
    try:
        start = datetime.strptime(raw, "%Y-%m-%d").date()
        end = datetime.strptime((today or today_opened_at())[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    if not business_days:
        return max(0, (end - start).days)
    try:
        import numpy as np

        # exit_policy.business_days_since 는 YYYYMMDD — 동일 busday_count
        return max(0, int(np.busday_count(np.datetime64(start.isoformat()), np.datetime64(end.isoformat()))))
    except Exception:
        return max(0, (end - start).days)


def _opened_at_of(lot: Lot | Holding, *, default: str = "") -> str:
    raw = str(getattr(lot, "opened_at", "") or "").strip()[:10]
    if raw:
        return raw
    return default


def merge_lots(lots: list[Lot] | list[Holding]) -> list[Holding]:
    """같은 종목코드끼리 수량 합산 · 평단 가중평균. 입력 순서(처음 나온 순) 유지, 수량 0 이하는 버림.
    opened_at 은 기존(먼저 나온) 값을 유지하고, 신규만 today."""
    merged: dict[str, Holding] = {}
    today = today_opened_at()
    for lot in lots:
        if lot.qty <= 0:
            continue
        code = normalize_stk_cd(lot.code)
        cur = merged.get(code)
        if cur is None:
            opened = _opened_at_of(lot, default=today)
            merged[code] = Holding(code, lot.name, int(lot.qty), float(lot.avg_price), opened)
            continue
        qty = cur.qty + int(lot.qty)
        cur.avg_price = (cur.cost + lot.qty * float(lot.avg_price)) / qty
        cur.qty = qty
        cur.name = cur.name or lot.name
        # 기존 opened_at 유지 (추가 매수분으로 리셋하지 않음)
        if not cur.opened_at:
            cur.opened_at = _opened_at_of(lot, default=today)
    return list(merged.values())


def parse_qty_line(line: str) -> tuple[str, int]:
    """'삼성전자 182' / '005930 100' → (종목명 또는 코드, 수량)."""
    text = line.split("#", 1)[0].replace("|", " ").replace("\t", " ").strip()
    if not text:
        raise ValueError("종목과 수량을 입력하세요")
    tokens = text.split()
    if len(tokens) < 2 or not _NUM.match(tokens[-1]):
        raise ValueError(f"형식 오류 '{line.strip()}' — '종목명 수량' (예: 삼성전자 182)")
    qty = float(tokens[-1].replace(",", ""))
    if qty <= 0 or qty != int(qty):
        raise ValueError(f"수량은 양의 정수여야 합니다: '{line.strip()}'")
    return " ".join(tokens[:-1]), int(qty)


def parse_lot_line(line: str) -> Lot | None:
    """'삼성전자 182 55,722' / '005930 182 55722' / '삼성전자|182|55722' → Lot. 빈 줄·주석(#)은 None.
    끝의 두 숫자가 수량·평단, 그 앞 전체가 종목명(공백 포함 가능) 또는 코드. 형식 오류는 ValueError."""
    text = line.split("#", 1)[0].replace("|", " ").replace("\t", " ").strip()
    if not text:
        return None
    tokens = text.split()
    if len(tokens) < 3 or not (_NUM.match(tokens[-1]) and _NUM.match(tokens[-2])):
        raise ValueError(f"형식 오류 '{line.strip()}' — '종목명 수량 평단' 순서로 입력하세요 (예: 삼성전자 182 55722)")
    qty = float(tokens[-2].replace(",", ""))
    price = float(tokens[-1].replace(",", ""))
    if qty <= 0 or qty != int(qty) or price <= 0:
        raise ValueError(f"수량은 양의 정수, 평단은 양수여야 합니다: '{line.strip()}'")
    who = " ".join(tokens[:-2])
    code = normalize_stk_cd(who) if who.isdigit() else ""
    return Lot(name="" if code else who, qty=int(qty), avg_price=price, code=code)


def resolve_lot_codes(lots: list[Lot], aliases: dict[str, str] | None = None) -> list[str]:
    """코드가 빈 매수분을 종목명으로 채운다 (aliases → 저장된 종목 목록 정확 일치). 로그인 불필요. 못 찾은 종목명 목록 반환."""
    from utils.stock_lookup import find_code_in_index, lookup_stock_name

    missing = []
    for lot in lots:
        if not lot.code:
            lot.code = (aliases or {}).get(lot.name) or find_code_in_index(lot.name) or ""
            if not lot.code:
                missing.append(lot.name)
                continue
        lot.name = lot.name or lookup_stock_name(lot.code)
    return missing


def load_lots_text(path: Path, aliases: dict[str, str] | None = None) -> list[Lot]:
    """'종목명(또는 코드) 수량 평단' 줄 목록 파일 → Lot (코드까지 채움). 형식 오류·못 찾은 종목명은 모아서 ValueError."""
    lots, errors = [], []
    for no, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        try:
            lot = parse_lot_line(line)
        except ValueError as exc:
            errors.append(f"{no}행: {exc}")
            continue
        if lot is None:
            continue
        if resolve_lot_codes([lot], aliases):
            errors.append(f"{no}행: 종목명 '{lot.name}' 을(를) 찾지 못했습니다 — 6자리 코드로 입력하세요")
            continue
        lots.append(lot)
    if errors:
        raise ValueError("\n".join(errors))
    return lots


class ExternalAccountManager:
    """외부 계좌 저장소. 모든 파일 접근은 모듈 RLock 안에서, 임시 파일 → os.replace 로 원자적 저장."""

    def __init__(self, path: Path = _FILE) -> None:
        self.path = path

    def _load(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "accounts": {}}
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"{self.path.name} 읽기 실패: {exc}") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("accounts"), dict):
            raise RuntimeError(f"{self.path.name} 형식 오류 (accounts 없음)")
        return raw

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def account_names(self) -> list[str]:
        with _lock:
            return list(self._load()["accounts"])

    def find(self, query: str) -> str | None:
        """대소문자·공백 무시 계좌명 일치."""
        q = query.replace(" ", "").lower()
        return next((n for n in self.account_names() if n.replace(" ", "").lower() == q), None)

    def info(self, account: str) -> dict:
        with _lock:
            return dict(self._load()["accounts"].get(account) or {})

    def holdings(self, account: str) -> list[Holding]:
        rows = self.info(account).get("holdings") or []
        out = []
        for row in rows:
            try:
                out.append(
                    Holding(
                        normalize_stk_cd(row["code"]),
                        str(row.get("name") or ""),
                        int(row["qty"]),
                        float(row["avg_price"]),
                        str(row.get("opened_at") or "")[:10],
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def _write(self, account: str, holdings: list[Holding], broker: str | None) -> list[Holding]:
        data = self._load()
        prev = data["accounts"].get(account) or {}
        prev_opened = {
            normalize_stk_cd(str(r.get("code") or "")): str(r.get("opened_at") or "")[:10]
            for r in (prev.get("holdings") or [])
            if isinstance(r, dict)
        }
        today = today_opened_at()
        rows_out = []
        for h in holdings:
            opened = (h.opened_at or prev_opened.get(h.code) or today)[:10]
            h.opened_at = opened
            rows_out.append({**asdict(h), "avg_price": round(h.avg_price, 4), "opened_at": opened})
        kept = {k: v for k, v in prev.items() if k not in ("broker", "updated_at", "holdings")}
        data["accounts"][account] = {
            **kept,
            "broker": broker if broker is not None else prev.get("broker", ""),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "holdings": rows_out,
        }
        self._save(data)
        return holdings

    def replace(self, account: str, lots: list[Lot] | list[Holding], broker: str | None = None) -> list[Holding]:
        """계좌 잔고를 lots 병합 결과로 통째로 교체 (초기화용)."""
        with _lock:
            return self._write(account, merge_lots(lots), broker)

    def add(self, account: str, lots: list[Lot] | list[Holding], broker: str | None = None) -> list[Holding]:
        """기존 잔고에 추가 매수분을 더해 병합 (같은 종목이면 수량 합산·평단 가중평균)."""
        with _lock:
            return self._write(account, merge_lots([*self.holdings(account), *lots]), broker)

    def remove(self, account: str, code: str) -> Holding | None:
        code = normalize_stk_cd(code)
        with _lock:
            rows = self.holdings(account)
            found = next((h for h in rows if h.code == code), None)
            if found:
                self._write(account, [h for h in rows if h.code != code], None)
            return found

    def update_holding(
        self,
        account: str,
        code: str,
        *,
        qty: int | None = None,
        avg_price: float | None = None,
        name: str | None = None,
    ) -> Holding | None:
        """보유 종목 수량·평단을 덮어쓴다(add 병합 아님). qty≤0 이면 삭제. 없는 종목이면 None."""
        code = normalize_stk_cd(code)
        with _lock:
            rows = self.holdings(account)
            found = next((h for h in rows if h.code == code), None)
            if found is None:
                return None
            new_qty = int(qty) if qty is not None else found.qty
            if new_qty <= 0:
                self._write(account, [h for h in rows if h.code != code], None)
                return found
            new_avg = float(avg_price) if avg_price is not None else found.avg_price
            if new_avg <= 0:
                raise ValueError("평단은 양수여야 합니다")
            updated = Holding(
                code,
                name if name else found.name,
                new_qty,
                new_avg,
                found.opened_at or today_opened_at(),
            )
            self._write(account, [updated if h.code == code else h for h in rows], None)
            return updated

    def delete_account(self, account: str) -> bool:
        with _lock:
            data = self._load()
            if data["accounts"].pop(account, None) is None:
                return False
            self._save(data)
            return True

    def mark_synced(self, account: str, *, source: str = "kis_balance") -> None:
        """잔고 sync 적용 후 메타만 갱신 (holdings 는 그대로)."""
        with _lock:
            data = self._load()
            block = data["accounts"].get(account)
            if not isinstance(block, dict):
                return
            block["last_sync_at"] = datetime.now().isoformat(timespec="seconds")
            block["last_sync_source"] = source
            data["accounts"][account] = block
            self._save(data)


manager = ExternalAccountManager()


# ---------------------------------------------------------------------------
# 실시간 평가
# ---------------------------------------------------------------------------


@dataclass
class PositionEval:
    holding: Holding
    price: int = 0
    change_pct: float | None = None
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and self.price > 0

    @property
    def value(self) -> float:
        return self.price * self.holding.qty

    @property
    def pnl(self) -> float:
        """평가손익 = (현재가 - 매입평균단가) × 보유수량."""
        return (self.price - self.holding.avg_price) * self.holding.qty

    @property
    def return_pct(self) -> float:
        """수익률(%) = (현재가 - 매입평균단가) / 매입평균단가 × 100."""
        avg = self.holding.avg_price
        return (self.price - avg) / avg * 100 if avg else 0.0


@dataclass
class ExternalPortfolio:
    account: str
    broker: str = ""
    positions: list[PositionEval] = field(default_factory=list)  # 평가금액 높은 순 (조회 실패는 맨 뒤)
    run_at: datetime = field(default_factory=datetime.now)

    def weight_pct(self, position: PositionEval) -> float:
        """종목 비중(%) = 종목 평가금액 / 총 평가금액 × 100 (조회 실패 종목은 0)."""
        total = self.total_value
        return position.value / total * 100 if position.ok and total else 0.0

    @property
    def evaluated(self) -> list[PositionEval]:
        return [p for p in self.positions if p.ok]

    @property
    def failed(self) -> list[PositionEval]:
        return [p for p in self.positions if not p.ok]

    @property
    def total_cost(self) -> float:
        """총 매입금액 = Σ(매입평균단가 × 보유수량) — 현재가 조회 실패 종목은 평가에서 함께 제외."""
        return sum(p.holding.cost for p in self.evaluated)

    @property
    def total_value(self) -> float:
        """총 평가금액 = Σ(현재가 × 보유수량)."""
        return sum(p.value for p in self.evaluated)

    @property
    def total_pnl(self) -> float:
        """총 평가손익 = 총 평가금액 - 총 매입금액."""
        return self.total_value - self.total_cost

    @property
    def total_return_pct(self) -> float:
        """총 수익률(%) = 총 평가손익 / 총 매입금액 × 100."""
        return self.total_pnl / self.total_cost * 100 if self.total_cost else 0.0


class ExternalAccountError(RuntimeError):
    """계좌 없음·잔고 없음 등 — 메시지는 사용자에게 그대로 보여 줄 수 있는 문장."""


def calculate_external_portfolio(account_name: str, host: str) -> ExternalPortfolio:
    """등록된 외부 계좌 보유 종목의 현재가(ka10001)를 조회해 종목별·계좌 종합 손익을 계산한다.
    종목 사이 0.25초 간격(키움 조회 제한) — 백그라운드 스레드에서 호출할 것."""
    account = manager.find(account_name)
    if account is None:
        names = ", ".join(manager.account_names()) or "없음"
        raise ExternalAccountError(f"등록되지 않은 계좌입니다: {account_name} (등록된 계좌: {names})")
    holdings = manager.holdings(account)
    if not holdings:
        raise ExternalAccountError(f"[{account}] 계좌에 등록된 보유 종목이 없습니다.")
    quotes = quote_items(host, [WatchItem(h.code, h.name, "") for h in holdings])
    positions = [PositionEval(h, q.price, q.change_pct, q.error) for h, q in zip(holdings, quotes)]
    positions.sort(key=lambda p: (p.ok, p.value if p.ok else 0.0), reverse=True)
    return ExternalPortfolio(account, manager.info(account).get("broker", ""), positions)
