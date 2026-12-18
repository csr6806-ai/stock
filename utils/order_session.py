"""시간대별 주문 경로 (정규장 외 프리·애프터마켓 포함) — kt10000/kt10001 공통.

실전 (KRX + NXT)
  08:00~08:50  NXT 프리마켓        지정가만 → 시장가 요청은 NXT 현재가 ± MARKET_TICKS 지정가로 변환
  08:50~09:00  KRX 장 시작 동시호가  09:00 시가 일괄 체결 (재주문 무의미)
  09:00~15:20  KRX 정규장 (실전 주문은 SOR=KRX+NXT 통합 유동성)
  15:20~15:30  KRX 장 마감 동시호가
  15:30~20:00  NXT 애프터마켓      지정가만 → 시장가 요청은 NXT 현재가 ± MARKET_TICKS 지정가로 변환
모의투자 (주문 TR 이 KRX 만 지원 — kt10000 명세 Notes, NXT 프리·애프터마켓 불가)
  08:00~09:00  장 시작 전 (09:00 시가 체결 대기) · 09:00~15:20 정규장 · 15:20~15:30 장 마감 동시호가
  15:40~16:00  KRX 장마감후 시간외 종가 (trde_tp 81, 당일 종가로 체결 — 지정가는 무시)
그 외 시간·주말은 주문을 보내지 않고 사유를 돌려준다 (공휴일은 판별하지 않음 — 서버 응답에 맡김).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time

from utils.krx_tick import align_krx_price, price_minus_ticks, price_plus_ticks

MARKET_TICKS = 2  # 지정가만 받는 시간대에 시장가 요청을 바꿀 때 현재가 대비 유리하게 줄 호가 수

_T = time


@dataclass(frozen=True)
class Session:
    name: str
    start: time
    end: time
    stex: str = "KRX"  # 주문 거래소 KRX / NXT
    continuous: bool = True  # 접속매매 (False = 동시호가·시간외 종가처럼 정해진 시각·가격에 체결)
    limit_only: bool = False  # 시장가 불가 (NXT 프리·애프터마켓)
    trde_tp: str = ""  # 고정 매매구분 (시간외 종가 81)


_REAL = (
    Session("NXT 프리마켓", _T(8, 0), _T(8, 50), stex="NXT", limit_only=True),
    Session("KRX 장 시작 동시호가", _T(8, 50), _T(9, 0), continuous=False),
    Session("KRX 정규장", _T(9, 0), _T(15, 20)),
    Session("KRX 장 마감 동시호가", _T(15, 20), _T(15, 30), continuous=False),
    Session("NXT 애프터마켓", _T(15, 30), _T(20, 0), stex="NXT", limit_only=True),
)
_MOCK = (
    Session("장 시작 전 (09:00 시가 체결)", _T(8, 0), _T(9, 0), continuous=False),
    Session("KRX 정규장", _T(9, 0), _T(15, 20)),
    Session("KRX 장 마감 동시호가", _T(15, 20), _T(15, 30), continuous=False),
    Session("KRX 장마감후 시간외 종가", _T(15, 40), _T(16, 0), continuous=False, trde_tp="81"),
)


@dataclass
class OrderRoute:
    """주문 바디에 넣을 거래소·매매구분·단가. blocked 가 있으면 주문하지 않는다."""

    stex: str = "KRX"
    trde_tp: str = "3"
    ord_uv: str = ""
    note: str = ""  # 정규장 외 주문일 때 사용자 안내 (예: NXT 애프터마켓 지정가 12,350원)
    blocked: str = ""


def is_mock() -> bool:
    from utils import session

    host = session.get_host_url() or ""
    if host:
        return "mockapi" in host
    return session.get_trading_mode() != "real"


def current_session(now: datetime | None = None, *, mock: bool | None = None) -> Session | None:
    """지금 주문 가능한 세션. 장외·주말이면 None."""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return None
    table = _MOCK if (is_mock() if mock is None else mock) else _REAL
    t = now.time()
    return next((s for s in table if s.start <= t < s.end), None)


def _closed_message(mock: bool) -> str:
    table = _MOCK if mock else _REAL
    hours = " · ".join(f"{s.name} {s.start:%H:%M}~{s.end:%H:%M}" for s in table)
    tail = " (모의투자는 KRX 만 지원 — NXT 프리·애프터마켓은 실전 계좌 전용)" if mock else ""
    return f"지금은 주문 가능한 시간이 아닙니다.\n주문 가능 시간(평일): {hours}{tail}"


def _quote(host: str, stk_cd: str, stex: str) -> tuple[int, int, int]:
    """(현재가, 하한가, 상한가). 거래소별 종목코드(NXT: '_NX')로 조회, 실패 시 0."""
    from api.ka10001 import fn_ka10001

    code = f"{stk_cd}_NX" if stex == "NXT" else stk_cd
    try:
        info = fn_ka10001(host, code)
    except Exception:
        return 0, 0, 0
    if info.get("return_code") not in (0, "0", None):
        return 0, 0, 0

    def num(key: str) -> int:
        try:
            return abs(int(float(str(info.get(key) or "0").replace(",", ""))))
        except ValueError:
            return 0

    return num("cur_prc"), num("lst_pric"), num("upl_pric")


def resolve_order_route(
    host: str,
    stk_cd: str,
    side: str,
    ord_uv: int | None,
    *,
    fill_priority: bool = False,
) -> OrderRoute:
    """side: 'buy' / 'sell'. ord_uv None = 시장가 요청.

    fill_priority: 매도 미체결 재주문 등 — 정규장 실전은 SOR + 최유리지정가(6)로 체결을 우선한다.
    """
    mock = is_mock()
    session = current_session(mock=mock)
    if session is None:
        return OrderRoute(blocked=_closed_message(mock))

    if session.trde_tp:
        note = f"{session.name} (당일 종가로 체결" + (", 지정가 무시)" if ord_uv is not None else ")")
        return OrderRoute(session.stex, session.trde_tp, "", note)

    if not session.limit_only:
        # 정규장: 실전은 KRX+NXT 통합(SOR)로 유동성 편중 미체결을 줄인다 (모의는 KRX만)
        stex = session.stex if mock or session.stex != "KRX" else "SOR"
        if ord_uv is None:
            # 시장가 매도: 실전은 최유리(6)+SOR. 모의는 RC4026으로 최유리·최우선 불가 → 시장가(3)
            if side == "sell":
                if mock:
                    note = f"{session.name} 시장가 (모의 · 최유리 불가 · {stex})"
                    return OrderRoute(stex, "3", "", note)
                tag = "미체결 재주문" if fill_priority else "체결우선"
                note = f"{session.name} 최유리지정가 ({tag} · {stex})"
                return OrderRoute(stex, "6", "", note)
            return OrderRoute(stex, "3", "")
        return OrderRoute(stex, "0", str(ord_uv))

    if ord_uv is not None:
        return OrderRoute(session.stex, "0", str(ord_uv), f"{session.name} 지정가 {ord_uv:,}원")

    cur, low, high = _quote(host, stk_cd, session.stex)
    if cur <= 0:
        return OrderRoute(
            blocked=f"{session.name}은 지정가만 가능한데 {session.stex} 현재가를 조회하지 못했습니다 "
            f"(NXT 거래 대상이 아닌 종목일 수 있음). 지정가로 다시 주문해 주세요.",
        )
    if side == "buy":
        price = price_plus_ticks(cur, MARKET_TICKS)
        if high:
            price = min(price, high)
    else:
        price = price_minus_ticks(cur, MARKET_TICKS)
        if low:
            price = max(price, low)
    price = align_krx_price(price)
    sign = "+" if side == "buy" else "-"
    note = f"{session.name} 지정가 {price:,}원 (시장가 불가 → 현재가 {cur:,}원 {sign}{MARKET_TICKS}틱)"
    return OrderRoute(session.stex, "0", str(price), note)


def blocked_result(route: OrderRoute) -> dict:
    """주문을 보내지 않은 경우 TR 응답 모양으로 돌려준다 (호출부의 실패 처리 재사용)."""
    return {"return_code": -1, "return_msg": route.blocked}


def route_note(result: dict) -> str:
    """주문 응답에 붙인 정규장 외 안내 (없으면 빈 문자열)."""
    note = result.get("order_session") if isinstance(result, dict) else ""
    return f"\n({note})" if note else ""
