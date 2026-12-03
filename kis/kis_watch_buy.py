"""kis watch buy — 키움 watch buy 와 같은 관심종목 게이트(조건·min_score) + 한투 현금 주문."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from kis.kis_account import inquire_balance_all, _int
from kis.kis_order import inquire_psbl_buy_qty, order_cash_buy
from kis.kis_quote import inquire_price
from kis.kis_session import KisSessionError
from kis.kis_total import KisTotalItem
from kis.kis_watch_screen import KisWatchScreen, screen_watchlist_kis
from trading.report_format import SEP, section_title
from trading.signal_log import record_buy_decisions
from trading.watchlist_manager import WatchItem
from utils.settings import get_auto_buy_settings, get_watch_settings


@dataclass
class KisWatchBuyCand:
    code: str
    name: str
    score: int
    qty: int = 0
    price: int = 0
    ord_no: str = ""
    skip: str = ""
    error: str = ""

    @property
    def ordered(self) -> bool:
        return bool(self.ord_no) and not self.error

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code


@dataclass
class KisWatchBuyResult:
    budget: int
    deposit: int
    min_score: int
    screen: KisWatchScreen
    ranked: list[KisWatchBuyCand] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)


def _deposit() -> int:
    raw = inquire_balance_all()
    out2 = raw.get("output2")
    if isinstance(out2, list):
        out2 = out2[0] if out2 else {}
    if not isinstance(out2, dict):
        out2 = {}
    return _int(out2.get("nxdy_excc_amt") or out2.get("dnca_tot_amt"))


def run_kis_watch_buy(
    budget: int,
    items: list[WatchItem],
    progress: Callable[[str], None] | None = None,
) -> KisWatchBuyResult:
    if budget < 10_000:
        raise KisSessionError("예산은 10,000원 이상")
    if not items:
        raise KisSessionError("관심종목이 비어 있습니다.")
    min_score = int(get_watch_settings()["min_score"])
    max_stocks = int(get_auto_buy_settings().get("max_stocks", 3))
    deposit = _deposit()
    if deposit < budget:
        raise KisSessionError(f"D+2 예수금 {deposit:,}원 < 예산 {budget:,}원")

    screen = screen_watchlist_kis(items, include_all=False, progress=progress)
    scored = [i for i in screen.ranked if i.total >= min_score]
    scored.sort(key=lambda x: x.total, reverse=True)
    targets = scored[:max_stocks]

    result = KisWatchBuyResult(
        budget=budget,
        deposit=deposit,
        min_score=min_score,
        screen=screen,
        unsupported=[
            "3분할 매수(fractional) 미지원",
            "entry_guard 미지원",
            "패닉 게이트·시황 Bear/Panic 비중 축소 미지원",
        ],
    )

    # signal_log 용: 채점된 전 종목 + 후보(주문/스킵)
    left = min(budget, deposit)
    per = max(10_000, budget // max(len(targets), 1)) if targets else 0
    cand_by_code: dict[str, KisWatchBuyCand] = {}

    for item in targets:
        code = item.data.stk_cd
        row = KisWatchBuyCand(code=code, name=item.chart.name or item.data.stk_nm or code, score=item.total)
        if left < 10_000:
            row.skip = "예산 소진·미배정"
            result.ranked.append(row)
            cand_by_code[code] = row
            continue
        try:
            price_out = inquire_price(code)
            pr = _int((price_out.get("output") or {}).get("stck_prpr"))
            row.price = pr
            if pr < 1:
                row.skip = "현재가 없음"
            else:
                alloc = min(left, per)
                psbl = inquire_psbl_buy_qty(code)
                qty = min(psbl, alloc // pr) if psbl else alloc // pr
                if qty < 1:
                    row.skip = f"1주 미만 (배정 {alloc:,}원)"
                else:
                    res = order_cash_buy(code, qty)
                    row.qty = qty
                    row.ord_no = res.order_no
                    left -= qty * pr
        except KisSessionError as exc:
            row.error = str(exc)[:100]
        result.ranked.append(row)
        cand_by_code[code] = row
        time.sleep(1.1)

    # 조건 통과·점수 미달도 후보 목록에 스킵으로 남겨 로그에 맞춤
    for item in screen.ranked:
        code = item.data.stk_cd
        if code in cand_by_code:
            continue
        if item.total < min_score:
            cand_by_code[code] = KisWatchBuyCand(
                code=code,
                name=item.chart.name or item.data.stk_nm or code,
                score=item.total,
                skip=f"점수 미달 ({item.total}점 < 기준 {min_score}점)",
            )

    record_buy_decisions(
        "watch_buy",
        screen.ranked,
        list(cand_by_code.values()),
        min_score,
    )
    # 조건 미통과는 TotalItem 이 없어 record 에 안 남음 → 별도 스킵 note
    _log_condition_skips(screen, min_score)
    return result


def _log_condition_skips(screen: KisWatchScreen, min_score: int) -> None:
    try:
        from trading import signal_log as sl

        rows = []
        for h in screen.unpassed:
            row = sl._base_row("watch_buy", h.code, h.name, 0, None)
            row.update(action=sl.ACTION_BUY_SKIP, note=f"조건 미통과 · {h.miss_brief}")
            rows.append(row)
        for h in screen.errors:
            row = sl._base_row("watch_buy", h.code, h.name, 0, None)
            row.update(action=sl.ACTION_BUY_SKIP, note=f"조건 조회 실패 · {h.error}")
            rows.append(row)
        if rows:
            sl._logged("watch_buy", sl._append(rows), "종목 매수 판단")
    except Exception as exc:
        print(f"[kis_watch_buy] signal_log 조건 스킵: {exc}", flush=True)


def format_kis_watch_buy_report(result: KisWatchBuyResult) -> str:
    lines = [
        *section_title(1, "kis watch buy"),
        f"* 예산 {result.budget:,}원 · 예수금 {result.deposit:,}원 · watchlist.min_score {result.min_score}점",
        f"* 조건 통과 {len(result.screen.passed)}/{len(result.screen.hits)} · 채점 {len(result.screen.ranked)}",
        f"* 데이터: {result.screen.data_note}",
        SEP,
    ]
    if result.unsupported:
        lines.append("* 키움 watch buy 대비 미지원: " + " · ".join(result.unsupported))
    if not result.ranked and not result.screen.ranked:
        lines.append("> 조건 통과·매수 후보 없음")
    for r in result.ranked:
        if r.ord_no:
            lines.append(f"* {r.label} — {r.score}점 · {r.qty:,}주 주문 {r.ord_no}")
        elif r.skip:
            lines.append(f"* {r.label} — 스킵: {r.skip}")
        elif r.error:
            lines.append(f"* {r.label} — 실패: {r.error}")
    below = [i for i in result.screen.ranked if i.total < result.min_score]
    if below:
        lines.append(SEP)
        lines.append(f"* 점수 미달 ({result.min_score}점 미만) {len(below)}종목")
        for i in below[:8]:
            lines.append(f" - {i.data.label} {i.total}점")
    if result.screen.unpassed:
        lines.append(SEP)
        lines.append(f"* 조건 미통과 {len(result.screen.unpassed)}종목 (매수 제외)")
        for h in result.screen.unpassed[:8]:
            lines.append(f" - {h.label}: {h.miss_brief}")
    return "\n".join(lines)
