"""한투 실잔고(TTTC8434R) ↔ external_accounts.json 드리프트 검사·동기화.

watch real JSON 은 수동 입력이라 부분매도·추가매수 후 누락되면 PnL·비중·액션이 왜곡된다.
sync 는 dry-run 기본, apply 만 replace. 삼증 등 타 계좌에 한투 잔고를 쓰지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from kis.kis_account import inquire_balance_all
from kis.kis_adapter import to_standard_portfolio
from kis.kis_session import KisSessionError, get_mode, is_logged_in
from trading.external_account import Holding, manager
from utils.stock_blacklist import normalize_stk_cd

SYNC_ACCOUNT = "한투"  # 한투 API 잔고를 적용할 수 있는 계좌명만


@dataclass
class HoldingDiff:
    code: str
    name: str
    kind: str  # new | del | qty | avg
    json_qty: int = 0
    live_qty: int = 0
    json_avg: float = 0.0
    live_avg: float = 0.0

    @property
    def brief(self) -> str:
        if self.kind == "new":
            return f"+ {self.name}({self.code}) 실잔고 {self.live_qty}주 @ {self.live_avg:,.0f}"
        if self.kind == "del":
            return f"- {self.name}({self.code}) JSON만 {self.json_qty}주 (실잔고 없음)"
        if self.kind == "qty":
            return (
                f"~ {self.name}({self.code}) 수량 {self.json_qty}→{self.live_qty} "
                f"(평단 JSON {self.json_avg:,.0f} / 실 {self.live_avg:,.0f})"
            )
        return (
            f"~ {self.name}({self.code}) 평단 {self.json_avg:,.0f}→{self.live_avg:,.0f} "
            f"(수량 {self.live_qty})"
        )


def assert_sync_account(account: str) -> str:
    """정규화된 계좌명. 한투만 허용."""
    name = manager.find(account) or account.strip()
    if name.replace(" ", "") != SYNC_ACCOUNT:
        raise KisSessionError(
            f"실잔고 sync 는 '{SYNC_ACCOUNT}' 계좌만 지원합니다 (요청: {account}). "
            "삼증 등에는 한투 API 잔고를 덮어쓰지 않습니다."
        )
    return SYNC_ACCOUNT


def _mode_label() -> str:
    try:
        mode = get_mode() or ""
    except Exception:
        mode = ""
    return {"paper": "모의", "real": "실전"}.get(mode, mode or "?")


def is_paper_mode() -> bool:
    return get_mode() == "paper"


def ledger_basis_note(account: str, json_count: int) -> str:
    """계좌 분석이 등록 잔고만으로 진행됐을 때 리포트에 붙일 한 줄. 대조가 됐으면 빈 문자열.

    실잔고 조회는 대조용일 뿐이므로 실패·0건이어도 분석을 막지 않는다.
    """
    head = f"> 기준: 등록 잔고 {json_count}종목"
    if is_paper_mode():
        return f"{head} (한투 모의 로그인 — 실잔고 대조 생략)"
    try:
        live = fetch_kis_holdings()
    except Exception as exc:  # noqa: BLE001
        print(f"[kis-watch-real-anal] 실잔고 대조 생략: {exc}", flush=True)
        return f"{head} (실잔고 조회 실패 — 대조 생략)"
    if not live:
        return f"{head} (로그인 계좌 실잔고 0건 — 계좌번호 확인 필요)"
    diffs = diff_holdings(manager.holdings(account), live)
    if diffs:
        print(f"[kis-watch-real-anal] 드리프트 {len(diffs)}건 — 등록 잔고 기준으로 분석 계속", flush=True)
    return ""


def fetch_kis_holdings() -> list[Holding]:
    if not is_logged_in():
        raise KisSessionError("kis login paper | kis login real")
    pf = to_standard_portfolio(inquire_balance_all())
    out: list[Holding] = []
    for pos in pf.positions.values():
        if pos.qty <= 0:
            continue
        out.append(
            Holding(
                normalize_stk_cd(pos.code),
                pos.name or pos.code,
                int(pos.qty),
                float(pos.avg_price),
            )
        )
    return out


def diff_holdings(json_rows: list[Holding], live_rows: list[Holding], *, avg_tol_pct: float = 0.5) -> list[HoldingDiff]:
    """수량·평단 드리프트. avg_tol_pct: 평단 상대오차(%) 미만이면 무시."""
    jmap = {h.code: h for h in json_rows}
    lmap = {h.code: h for h in live_rows}
    diffs: list[HoldingDiff] = []
    for code in sorted(set(jmap) | set(lmap)):
        j, live = jmap.get(code), lmap.get(code)
        if j is None and live is not None:
            diffs.append(
                HoldingDiff(code, live.name, "new", live_qty=live.qty, live_avg=live.avg_price)
            )
            continue
        if live is None and j is not None:
            diffs.append(HoldingDiff(code, j.name, "del", json_qty=j.qty, json_avg=j.avg_price))
            continue
        assert j is not None and live is not None
        name = live.name or j.name
        if j.qty != live.qty:
            diffs.append(
                HoldingDiff(
                    code, name, "qty",
                    json_qty=j.qty, live_qty=live.qty,
                    json_avg=j.avg_price, live_avg=live.avg_price,
                )
            )
            continue
        base = j.avg_price or live.avg_price or 1.0
        if abs(j.avg_price - live.avg_price) / base * 100 >= avg_tol_pct:
            diffs.append(
                HoldingDiff(
                    code, name, "avg",
                    json_qty=j.qty, live_qty=live.qty,
                    json_avg=j.avg_price, live_avg=live.avg_price,
                )
            )
    return diffs


def format_diff_report(
    account: str,
    diffs: list[HoldingDiff],
    *,
    applied: bool = False,
    json_count: int | None = None,
    live_count: int | None = None,
    empty_live_blocked: bool = False,
) -> str:
    head = f"[{account}] 실잔고 sync {'적용 완료' if applied else 'dry-run'} · {_mode_label()}"
    if empty_live_blocked:
        return (
            f"{head}\n"
            f"* 실잔고 0건 · JSON {json_count or 0}건 — JSON 전체 삭제 위험이 있어 apply 를 막았습니다.\n"
            "> kis login real 로 실전 로그인했는지, 잔고 조회(kis r)에 종목이 나오는지 확인하세요.\n"
            "> 정말 전량 매도 후 JSON 을 비우려면: kis watch real 한투 sync apply force"
        )
    if not diffs:
        return f"{head}\n* 드리프트 없음 (JSON = 한투 실잔고)"
    lines = [head, f"* 불일치 {len(diffs)}건"]
    if json_count is not None and live_count is not None:
        lines.append(f"* 대비: JSON {json_count}종목 · 실잔고 {live_count}종목")
    for d in diffs[:20]:
        lines.append(f"* {d.brief}")
    if len(diffs) > 20:
        lines.append(f"* ... 외 {len(diffs) - 20}건")
    only_del = bool(diffs) and all(d.kind == "del" for d in diffs)
    if not applied:
        if only_del and (live_count == 0):
            lines.append("> 주의: 실잔고가 비어 있습니다. 모의 로그인·계좌 불일치 가능 — kis r 확인 후 apply")
        if is_paper_mode():
            lines.append("> 모의 로그인 잔고입니다 — 실계좌와 무관하며 apply 할 수 없습니다")
        else:
            lines.append("> 반영: kis watch real 한투 sync apply")
    return "\n".join(lines)


def apply_sync(
    account: str,
    live: list[Holding] | None = None,
    *,
    force: bool = False,
) -> tuple[list[Holding], list[HoldingDiff]]:
    """실잔고로 JSON replace. (저장된 holdings, 적용 전 diff).

    live 가 비어 있고 JSON 에 종목이 있으면 실수 삭제를 막는다 (force=True 로만 허용).
    모의 잔고는 실계좌와 무관하므로 force 여도 반영하지 않는다.
    """
    account = assert_sync_account(account)
    if is_paper_mode():
        raise KisSessionError(
            f"[{account}] 모의 로그인 상태라 sync apply 를 막았습니다 — "
            "모의 잔고가 등록된 실계좌 잔고를 덮어씁니다. kis login real 후 다시 실행하세요."
        )
    live = live if live is not None else fetch_kis_holdings()
    before = manager.holdings(account)
    diffs = diff_holdings(before, live)
    if not live and before and not force:
        raise KisSessionError(
            f"실잔고 0건인데 JSON {len(before)}종목이 있습니다 — "
            "모의/실전·계좌를 확인하세요. 강제 반영: kis watch real 한투 sync apply force"
        )
    manager.replace(account, live, broker="한국투자증권")
    manager.mark_synced(account, source="kis_balance")
    return manager.holdings(account), diffs


def check_drift(account: str = SYNC_ACCOUNT) -> list[HoldingDiff]:
    """스케줄용 — 로그인·한투만. 실패 시 빈 목록."""
    try:
        account = assert_sync_account(account)
        live = fetch_kis_holdings()
        return diff_holdings(manager.holdings(account), live)
    except Exception as exc:
        print(f"[kis_external_sync] drift 검사 생략: {exc}", flush=True)
        return []
