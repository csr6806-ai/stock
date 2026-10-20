"""주식호가요청 (ka10004) — 매도·매수 10단계 호가와 잔량.
참조: /tr_docs/ka10004.md
"""

from __future__ import annotations

from dataclasses import dataclass, field

from api.client import post_api
from utils.session import get_token, get_trading_mode

_SELL_KEYS = [("sel_fpr_bid", "sel_fpr_req")] + [(f"sel_{n}th_pre_bid", f"sel_{n}th_pre_req") for n in range(2, 11)]
_BUY_KEYS = [("buy_fpr_bid", "buy_fpr_req")] + [(f"buy_{n}th_pre_bid", f"buy_{n}th_pre_req") for n in range(2, 11)]


def fn_ka10004(host: str, stk_cd: str, cont_yn: str = "N", next_key: str = "") -> dict:
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    body, _ = post_api(
        host,
        "/api/dostk/mrkcond",
        api_id="ka10004",
        token=token,
        body={"stk_cd": stk_cd},
        cont_yn=cont_yn,
        next_key=next_key,
    )
    return body


def _abs_int(raw) -> int:
    text = str(raw or "").replace(",", "").strip().lstrip("+-")
    try:
        return int(float(text)) if text else 0
    except ValueError:
        return 0


@dataclass
class OrderBook:
    asks: list[tuple[int, int]] = field(default_factory=list)  # (호가, 잔량) 최우선부터
    bids: list[tuple[int, int]] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.asks or not self.bids

    @property
    def best_ask(self) -> int:
        return self.asks[0][0] if self.asks else 0

    @property
    def best_bid(self) -> int:
        return self.bids[0][0] if self.bids else 0

    def ask_amount(self, levels: int = 5) -> int:
        return sum(p * q for p, q in self.asks[:levels])

    def bid_amount(self, levels: int = 5) -> int:
        return sum(p * q for p, q in self.bids[:levels])


def _side(body: dict, keys: list[tuple[str, str]]) -> list[tuple[int, int]]:
    out = []
    for pk, qk in keys:
        price, qty = _abs_int(body.get(pk)), _abs_int(body.get(qk))
        if price <= 0:
            break
        out.append((price, qty))
    return out


def fetch_order_book(host: str, stk_cd: str) -> OrderBook:
    """호가 10단계. 장 외·필드 없음이면 빈 OrderBook, 조회 실패는 RuntimeError."""
    body = fn_ka10004(host, stk_cd)
    if body.get("return_code") not in (0, "0", None):
        raise RuntimeError(body.get("return_msg") or "ka10004 조회 실패")
    return OrderBook(_side(body, _SELL_KEYS), _side(body, _BUY_KEYS))
