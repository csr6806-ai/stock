"""포트폴리오 리스크 관리 — 섹터 과몰입 방지 + 시황 연동 최대 주식 비중 (Pre-trade Risk Check · 리밸런싱).

개별 종목 점수와 무관하게 계좌 전체 노출을 통제하는 상위 계층. 기준값은 settings portfolio_risk.
Bear(equity_bear_pct)는 약세장 저가 매수 여력을 넓히고, Panic(equity_panic_pct)만 더 보수적으로 둔다.

[데이터 소스]
  섹터  portfolio_manager.stock_sector — 키움 ka10099 upName, 로컬 캐시.
  보유  portfolio_manager.get_portfolio (kt00004) + (옵션) 한투·삼증 타사 보유 읽기전용 합산.
  시황  market_analyzer.get_market_status — KOSPI·KOSDAQ Market Score · Panic.

[다계좌]
  include_external_accounts=true 이면 한투·삼증 평가액을 시황 주식비중(equity) 한도에 합산.
  sector_include_external=false(기본) 이면 섹터 과노출(종목 수·비중 hard/soft)은 키움만 본다.
  sector_include_external=true 이면 섹터도 다계좌 합산(동일 종목 1회 계수·평가액 합산).
  업종 미확인(기타)은 명명 섹터 종목 수에 넣지 않음.
  리밸런싱 매도 후보는 키움(kt00004) 보유만 — 타사 is_external 절대 포함 금지.
  타사 로드 실패 시 FALLBACK_KIWOOM_ONLY (주문 차단 없음).

[로그] logs/portfolio_risk.log + 콘솔. 텔레그램 사유는 이모지 없이 [Risk]/[Market] 라벨.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from trading.portfolio_manager import Portfolio, Position, stock_market_code, stock_sector

ACTION_ALLOW = "ALLOW"
ACTION_SCALE = "SCALE"
ACTION_REJECT = "REJECT"
STATUS_OK = "OK"
STATUS_DISABLED = "DISABLED"
STATUS_FALLBACK = "FALLBACK_KIWOOM_ONLY"
_LOG_FILE = Path(__file__).resolve().parent.parent / "logs" / "portfolio_risk.log"
_DATA_DIR = Path(__file__).resolve().parent.parent / "config" / "data"
_EXT_CACHE: dict[str, Any] = {"at": 0.0, "key": "", "positions": [], "status": STATUS_OK}


def _build_logger() -> logging.Logger:
    logger = logging.getLogger("ai_stock.portfolio_risk")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(_LOG_FILE, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    except OSError as exc:
        print(f"[portfolio_risk] 로그 파일 열기 실패 (콘솔만 기록): {exc}", flush=True)
    return logger


_log = _build_logger()


def _emit(level: int, message: str) -> None:
    _log.log(level, message)
    print(f"[portfolio_risk] {message}", flush=True)


# ---------------------------------------------------------------------------
# 결과 타입
# ---------------------------------------------------------------------------


@dataclass
class ExternalPosition:
    """타사 보유 읽기전용 익스포저 (청산 후보 금지)."""

    code: str
    name: str = ""
    sector: str = ""
    eval_amount: float = 0.0
    source: str = ""
    is_external: bool = True


@dataclass
class ExposureLimit:
    score: float  # 가중 Market Score
    regime: str  # Bull / Neutral / Bear
    limit_pct: float
    panic: bool = False
    detail: str = ""
    current_equity_pct: float = 0.0
    max_additional_buy: float = 0.0
    total_base: float = 0.0
    kiwoom_assets: float = 0.0
    ext_eval_total: float = 0.0
    external_sync_status: str = STATUS_OK

    @property
    def label(self) -> str:
        panic = " · Panic 포함" if self.panic else ""
        return f"{self.regime} (가중 시황 {self.score:+.1f}{panic}) → 주식 최대 {self.limit_pct:g}%"


@dataclass
class RiskDecision:
    action: str
    requested: int
    allowed: int
    sector: str = ""
    reasons: list[str] = field(default_factory=list)
    limit: ExposureLimit | None = None
    external_sync_status: str = STATUS_OK

    @property
    def message(self) -> str:
        return " / ".join(self.reasons)

    @property
    def rejected(self) -> bool:
        return self.action == ACTION_REJECT


@dataclass
class RebalanceSell:
    code: str
    name: str
    qty: int
    price: int
    return_bp: int | None
    reason: str

    @property
    def amount(self) -> int:
        return self.qty * self.price


@dataclass
class RebalancePlan:
    limit: ExposureLimit
    assets: int
    equity: int
    target: int  # 목표 주식액
    excess: int  # 이미 매도 대기분을 뺀 초과액
    sells: list[RebalanceSell] = field(default_factory=list)
    external_sync_status: str = STATUS_OK
    skipped_dust: int = 0

    @property
    def needed(self) -> bool:
        return bool(self.sells)

    @property
    def headline(self) -> str:
        pct = self.equity / self.assets * 100 if self.assets else 0.0
        return (
            f"[Market] {self.limit.label} · 현재 주식 비중 {pct:.1f}% "
            f"(주식 {self.equity:,}원 / 목표 {self.target:,}원, 초과 {self.excess:,}원)"
        )


# ---------------------------------------------------------------------------
# 타사 익스포저 수집 (TTL 캐시 · fail-open)
# ---------------------------------------------------------------------------


def _safe_amt(raw, default: float = 0.0) -> float:
    """평가액 등 — pandas.NA / 비정상 값은 0."""
    try:
        from utils.formatters import to_float

        return float(to_float(raw, default) or default)
    except Exception:
        return default


_UNKNOWN_SECTORS = frozenset({"", "기타", "미분류", "UNKNOWN", "unknown"})


def _norm_sector(raw: str | None) -> str:
    sector = str(raw or "").strip()
    if not sector or sector in _UNKNOWN_SECTORS or sector.upper() == "UNKNOWN":
        return "기타"
    return sector


def _scope_match(scope: list[str], label: str) -> bool:
    needle = label.replace(" ", "").lower()
    for item in scope:
        token = str(item).replace(" ", "").lower()
        if not token:
            continue
        if token == needle or token in needle or needle in token:
            return True
    return False


def _resolve_host() -> str:
    """키움 시세 호스트. config.HOST 는 없고, 로그인 세션의 get_host_url 이 정본이다."""
    try:
        from utils.session import get_host_url

        host = str(get_host_url() or "").strip()
        if host:
            return host
    except Exception:
        pass
    try:
        from config import config as cfg

        return str(getattr(cfg, "HOST", "") or getattr(cfg, "host", "") or "").strip()
    except Exception:
        return ""


def _positions_from_ledger(
    account_name: str,
    source: str,
    sector_of: Callable[[str], str],
    host: str,
) -> list[ExternalPosition]:
    """타사 보유를 현재가(ka10001)로 평가한다. 시세가 없는 종목만 장부원가."""
    from trading.external_account import calculate_external_portfolio, manager

    account = manager.find(account_name) or account_name
    holdings = list(manager.holdings(account) or [])
    if not holdings:
        return []
    priced: dict[str, float] = {}
    if host:
        try:
            pf = calculate_external_portfolio(account, host)
            for p in pf.positions:
                if p.ok and _safe_amt(p.value) > 0:
                    priced[str(p.holding.code)] = _safe_amt(p.value)
        except Exception as exc:
            _emit(logging.WARNING, f"{source} 실시간 평가 실패 — 장부원가 사용: {exc}")
    out: list[ExternalPosition] = []
    cost_n = 0
    for h in holdings:
        amount = priced.get(str(h.code))
        if amount is None or amount <= 0:
            amount = _safe_amt(h.cost)
            cost_n += 1
        out.append(
            ExternalPosition(
                code=h.code,
                name=h.name or h.code,
                sector=_norm_sector(sector_of(h.code)),
                eval_amount=amount,
                source=source,
            )
        )
    if cost_n:
        _emit(
            logging.INFO,
            f"{source} 평가 {len(out) - cost_n}종 시세 · {cost_n}종 장부원가",
        )
    return out


def _positions_from_hantu(sector_of: Callable[[str], str], host: str) -> list[ExternalPosition]:
    return _positions_from_ledger("한투", "한투", sector_of, host)


def _latest_samsung_xlsx() -> Path | None:
    candidates: list[Path] = []
    for folder in (_DATA_DIR / "samsung", _DATA_DIR, Path(__file__).resolve().parent.parent):
        if folder.is_dir():
            candidates.extend(folder.glob("BALANCE_*.xlsx"))
            candidates.extend(folder.glob("BALANCE_*.xls"))
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def _positions_from_samsung(
    sector_of: Callable[[str], str], host: str = ""
) -> list[ExternalPosition]:
    from trading.samsung_balance import parse_samsung_balance
    from utils.stock_lookup import find_code_in_index

    if host:
        live = _positions_from_ledger("삼증", "삼증", sector_of, host)
        if live:
            from trading.external_account import manager

            account = manager.find("삼증")
            costs = (
                {h.code: _safe_amt(h.cost) for h in manager.holdings(account)} if account else {}
            )
            marked = any(abs(p.eval_amount - costs.get(p.code, -1.0)) >= 1.0 for p in live)
            if marked:
                return live

    path = _latest_samsung_xlsx()
    if path is None:
        # 엑셀 없으면 external_accounts 의 삼증 장부원가
        from trading.external_account import manager

        account = manager.find("삼증")
        if not account:
            return []
        out: list[ExternalPosition] = []
        for h in manager.holdings(account):
            out.append(
                ExternalPosition(
                    code=h.code,
                    name=h.name or h.code,
                    sector=_norm_sector(sector_of(h.code)),
                    eval_amount=_safe_amt(h.cost),
                    source="삼증",
                )
            )
        return out

    sheet = parse_samsung_balance(path)
    out = []
    for row in sheet.rows:
        code = find_code_in_index(row.name) or ""
        if not code:
            # 코드 미확인 — 평가액만 총주식에 반영, 섹터는 기타
            code = f"NAME:{row.name}"
            sector = "기타"
        else:
            sector = _norm_sector(sector_of(code))
        eval_amt = _safe_amt(row.value)
        if eval_amt <= 0:
            px = _safe_amt(row.price)
            eval_amt = px * row.qty if px > 0 else _safe_amt(row.cost)
        out.append(
            ExternalPosition(
                code=code,
                name=row.name,
                sector=sector,
                eval_amount=max(eval_amt, 0.0),
                source="삼증",
            )
        )
    return out


def _collect_external_positions(
    scope: list[str],
    ttl_sec: int,
    *,
    sector_of: Callable[[str], str] | None = None,
    host: str | None = None,
    force: bool = False,
) -> tuple[list[ExternalPosition], str]:
    """타사 보유 스냅샷. 실패 시 ([], FALLBACK_KIWOOM_ONLY)."""
    sector_fn = sector_of or stock_sector
    scope = [str(s).strip() for s in (scope or []) if str(s).strip()]
    cache_key = f"{','.join(scope)}|{ttl_sec}"
    now = time.monotonic()
    if (
        not force
        and _EXT_CACHE.get("key") == cache_key
        and now - float(_EXT_CACHE.get("at") or 0) < max(0, int(ttl_sec))
    ):
        return list(_EXT_CACHE.get("positions") or []), str(_EXT_CACHE.get("status") or STATUS_OK)

    positions: list[ExternalPosition] = []
    status = STATUS_OK
    try:
        host_s = (host if host is not None else _resolve_host()).strip()
        if any(_scope_match(scope, label) for label in ("한투", "한국투자")):
            try:
                positions.extend(_positions_from_hantu(sector_fn, host_s))
            except Exception as exc:
                _emit(logging.WARNING, f"한투 익스포저 수집 실패: {exc}")
                status = STATUS_FALLBACK
        if any(_scope_match(scope, label) for label in ("삼증", "삼성증권", "삼성")):
            try:
                positions.extend(_positions_from_samsung(sector_fn, host_s))
            except Exception as exc:
                _emit(logging.WARNING, f"삼증 익스포저 수집 실패: {exc}")
                status = STATUS_FALLBACK
        # 부분 실패 + 일부 성공 → OK 로 유지하되 경고만. 전부 실패했고 scope 비어있지 않으면 fallback
        if status == STATUS_FALLBACK and not positions:
            status = STATUS_FALLBACK
        elif status == STATUS_FALLBACK and positions:
            status = STATUS_OK  # 일부라도 있으면 합산 사용
    except Exception as exc:
        _emit(logging.WARNING, f"타사 익스포저 수집 예외 — 키움만 사용: {exc}")
        positions, status = [], STATUS_FALLBACK

    _EXT_CACHE.update({"at": now, "key": cache_key, "positions": list(positions), "status": status})
    return list(positions), status


def clear_external_cache() -> None:
    _EXT_CACHE.update({"at": 0.0, "key": "", "positions": [], "status": STATUS_OK})


def format_multi_account_risk_block(
    *,
    kiwoom_assets: float,
    ext_eval_total: float,
    total_base: float,
    equity_pct: float,
    limit_pct: float,
    room: float,
    sector: str = "",
    sector_count: int = 0,
    sector_max_count: int = 3,
    sector_pct: float = 0.0,
    hard_pct: float = 30.0,
    skipped_dust: int = 0,
    sector_include_external: bool = False,
    verdict: str = "OK",
    detail: str = "",
) -> str:
    """텔레그램용 다계좌 리스크 요약 (이모지 금지)."""
    lines = [
        "====================",
        "[1] 포트폴리오 리스크 및 섹터 종목수 점검",
        f"* 기준 자산: 키움 {kiwoom_assets:,.0f}원 + 타사(한투/삼증) {ext_eval_total:,.0f}원 = {total_base:,.0f}원",
        f"* 총 주식 비중: {equity_pct:.1f}% / 한도 {limit_pct:.1f}% (여력 {room:,.0f}원)",
    ]
    if sector and sector != "기타":
        over = " 초과" if sector_pct > hard_pct else ""
        lines.append(
            f"* 섹터 종목수: {sector} {sector_count}/{sector_max_count} "
            f"({sector_pct:.1f}% / 한도 {hard_pct:.1f}%{over})"
        )
    ext_mode = "다계좌 합산" if sector_include_external else "키움 단독 집계 유지"
    lines.append(f"- 외부계좌 반영: sector_include_external={sector_include_external} ({ext_mode})")
    if skipped_dust > 0:
        lines.append(f"- 리밸런싱 우선순위: 저점수·손실 종목 우선, 소액 더스트 {skipped_dust}건 제외")
    if detail:
        lines.append(f"- {detail}")
    lines.append(f"> 판정: {verdict}")
    lines.append("====================")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 관리자
# ---------------------------------------------------------------------------


class PortfolioRiskManager:
    """섹터·주식 비중 판정 (순수 계산 — 보유·시황 데이터는 호출 측이 넘긴다)."""

    def __init__(
        self,
        cfg: dict | None = None,
        *,
        sector_of: Callable[[str], str] | None = None,
        market_of: Callable[[str], str] | None = None,
        external_loader: Callable[..., tuple[list[ExternalPosition], str]] | None = None,
    ) -> None:
        if cfg is None:
            from utils.settings import get_portfolio_risk

            cfg = get_portfolio_risk()
        self.cfg = cfg
        self.sector_of = sector_of or stock_sector
        self.market_of = market_of or stock_market_code
        self._external_loader = external_loader

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    def _resolve_external(
        self, ext_positions: list[ExternalPosition] | None = None
    ) -> tuple[list[ExternalPosition], str]:
        if ext_positions is not None:
            return list(ext_positions), STATUS_OK
        if not bool(self.cfg.get("include_external_accounts", True)):
            return [], STATUS_DISABLED
        scope = list(self.cfg.get("external_accounts_scope") or ["한투", "삼증"])
        ttl = int(self.cfg.get("external_cache_ttl_sec", 180) or 0)
        if self._external_loader is not None:
            try:
                return self._external_loader(scope, ttl)
            except Exception as exc:
                _emit(logging.WARNING, f"external_loader 실패 — 키움만: {exc}")
                return [], STATUS_FALLBACK
        try:
            return _collect_external_positions(scope, ttl, sector_of=self.sector_of)
        except Exception as exc:
            _emit(logging.WARNING, f"타사 수집 실패 — 키움만: {exc}")
            return [], STATUS_FALLBACK

    def _asset_bases(
        self, portfolio: Portfolio, ext: list[ExternalPosition]
    ) -> tuple[float, float, float, float]:
        kiwoom_total = max(float(portfolio.market_assets), 0.0)
        ext_eval_total = sum(max(float(p.eval_amount), 0.0) for p in ext)
        total_base = max(kiwoom_total + ext_eval_total, 1.0)
        equity_value_all = max(float(portfolio.equity_value), 0.0) + ext_eval_total
        return kiwoom_total, ext_eval_total, total_base, equity_value_all

    # -- 시황 연동 주식 비중 ------------------------------------------------

    def exposure_limit(
        self,
        portfolio: Portfolio,
        markets: dict[str, Any],
        extra: list[tuple[str, int]] | None = None,
        *,
        ext_positions: list[ExternalPosition] | None = None,
    ) -> ExposureLimit:
        """보유(+추가 주문) 평가금액으로 가중한 시황 점수 → 최대 주식 비중."""
        cfg = self.cfg
        ext, sync_status = self._resolve_external(ext_positions)
        kiwoom_total, ext_eval_total, total_base, equity_value_all = self._asset_bases(portfolio, ext)

        weights: dict[str, float] = {}
        for p in portfolio.positions.values():
            weights[self.market_of(p.code)] = weights.get(self.market_of(p.code), 0.0) + p.evaluation
        for ep in ext:
            if str(ep.code).startswith("NAME:"):
                continue
            mkt = self.market_of(ep.code)
            weights[mkt] = weights.get(mkt, 0.0) + float(ep.eval_amount)
        for code, amount in extra or []:
            weights[self.market_of(code)] = weights.get(self.market_of(code), 0.0) + amount
        usable = {m: w for m, w in weights.items() if m in markets and w > 0}
        if not usable:
            usable = {m: 1.0 for m in markets}
        if not usable:
            lim = ExposureLimit(
                0.0, "Unknown", float(cfg["equity_neutral_pct"]), detail="시황 조회 실패 → 중립 한도"
            )
        else:
            total = sum(usable.values())
            score = sum(markets[m].score * w for m, w in usable.items()) / total
            panic = any(markets[m].panic for m in usable)
            detail = " · ".join(
                f"{markets[m].kr_name} {markets[m].score:+d}×{w / total:.0%}" for m, w in usable.items()
            )
            if panic:
                # Panic(급락)은 Bear보다 보수적 현금 비중 유지. 일반 Bear는 저가 매수 여력을 넓게 둔다.
                lim = ExposureLimit(
                    score,
                    "Bear",
                    float(cfg.get("equity_panic_pct", cfg.get("equity_bear_pct", 50.0))),
                    True,
                    detail,
                )
            elif score <= float(cfg["bear_max_score"]):
                lim = ExposureLimit(score, "Bear", float(cfg["equity_bear_pct"]), False, detail)
            elif score >= float(cfg["bull_min_score"]):
                lim = ExposureLimit(score, "Bull", float(cfg["equity_bull_pct"]), False, detail)
            else:
                lim = ExposureLimit(score, "Neutral", float(cfg["equity_neutral_pct"]), False, detail)

        lim.kiwoom_assets = kiwoom_total
        lim.ext_eval_total = ext_eval_total
        lim.total_base = total_base
        lim.current_equity_pct = equity_value_all / total_base * 100.0
        lim.max_additional_buy = max(0.0, total_base * (lim.limit_pct / 100.0) - equity_value_all)
        lim.external_sync_status = sync_status
        return lim

    # -- 매수 사전 검사 -----------------------------------------------------

    def evaluate_buy(
        self,
        portfolio: Portfolio,
        code: str,
        amount: int,
        *,
        markets: dict[str, Any],
        pending: list[tuple[str, int]] | None = None,
        name: str = "",
        soft: bool = True,
        ext_positions: list[ExternalPosition] | None = None,
    ) -> RiskDecision:
        """신규·추가 매수 1건. pending = 같은 실행에서 이미 접수했지만 잔고에 아직 없는 (종목, 금액).
        soft=False: Hard 기각·주식 비중 여력만 본다."""
        pending = list(pending or [])
        decision = RiskDecision(ACTION_ALLOW, amount, amount)
        if not self.enabled or amount <= 0:
            return decision
        cfg = self.cfg
        ext, sync_status = self._resolve_external(ext_positions)
        decision.external_sync_status = sync_status
        kiwoom_total, ext_eval_total, total_base, equity_value_all = self._asset_bases(portfolio, ext)
        if portfolio.market_assets <= 0 and ext_eval_total <= 0:
            decision.reasons.append("총자산 미확인 — 포트폴리오 검사 생략")
            return decision
        label = name or code

        # 1) 섹터 집중도 — 기본은 키움만 (타사 제외). sector_include_external 시 다계좌 합산.
        sector = _norm_sector(self.sector_of(code))
        decision.sector = "" if sector == "기타" else sector
        scale = 1.0
        use_ext_sector = bool(cfg.get("sector_include_external", False))
        if sector != "기타":
            members: dict[str, float] = {}
            kiwoom_sector = 0.0
            ext_sector = 0.0
            for p in portfolio.positions.values():
                if _norm_sector(self.sector_of(p.code)) == sector:
                    members[p.code] = members.get(p.code, 0.0) + float(p.evaluation)
                    kiwoom_sector += float(p.evaluation)
            if use_ext_sector:
                for ep in ext:
                    if _norm_sector(ep.sector) == sector and not str(ep.code).startswith("NAME:"):
                        members[ep.code] = members.get(ep.code, 0.0) + float(ep.eval_amount)
                        ext_sector += float(ep.eval_amount)
            pending_sector = 0.0
            for c, a in pending:
                if _norm_sector(self.sector_of(c)) == sector:
                    members[c] = members.get(c, 0.0) + float(a)
                    pending_sector += float(a)
            held = code in members
            # 후보 본인 제외한 기존 보유 종목 수 (스케일인 시 카운트 게이트 면제)
            sector_count = len(members) if not held else max(0, len(members) - 1)
            count_after = len(members) if held else len(members) + 1
            # held 면 members 에 이미 평가액만 있고 주문액은 추가
            if held:
                value_after = sum(members.values()) + amount
            else:
                value_after = sum(members.values()) + amount
            # 비중 분모: 타사 섹터 제외 시 키움 자산 기준, 합산 시 total_base
            weight_base = total_base if use_ext_sector else max(kiwoom_total, 1.0)
            weight_after = value_after / weight_base * 100.0
            try:
                max_n = int(cfg.get("sector_max_count", 3))
            except (TypeError, ValueError):
                max_n = 3
            try:
                soft_count = int(cfg.get("sector_soft_count", 2))
            except (TypeError, ValueError):
                soft_count = 2
            try:
                soft_scale = float(cfg.get("sector_soft_scale", 0.7))
            except (TypeError, ValueError):
                soft_scale = 0.7
            soft_scale = max(0.1, min(1.0, soft_scale))
            try:
                enforce_above = float(cfg.get("sector_count_enforce_above_pct", 15.0))
            except (TypeError, ValueError):
                enforce_above = 15.0
            enforce_above = max(0.0, enforce_above)
            if soft_count >= max_n > 0:
                soft_count = max_n  # soft >= hard 이면 soft 스케일 생략(하드만)
            hard = float(cfg["sector_hard_pct"])
            soft_pct = float(cfg["sector_soft_pct"])
            soft2 = float(cfg["sector_soft2_pct"])
            state = f"{sector} {count_after}종목·주문 후 비중 {weight_after:.1f}%"
            breakdown = (
                f"키움 {kiwoom_sector:,.0f}원 / 타사 {ext_sector:,.0f}원"
                if use_ext_sector
                else f"키움 {kiwoom_sector:,.0f}원 (타사 제외)"
            )
            sector_eval_amt = sum(members.values())
            exposure_base = weight_base if weight_base > 0 else 0.0
            if exposure_base > 0:
                sector_exposure_pct = sector_eval_amt / exposure_base * 100.0
            else:
                sector_exposure_pct = 0.0
            count_exposure_ok = exposure_base > 0 and sector_exposure_pct + 1e-9 >= enforce_above
            if (not held) and max_n > 0 and not count_exposure_ok:
                decision.reasons.append(
                    f"[Risk] SECTOR_COUNT_BYPASS_LOW_PCT {sector} "
                    f"{sector_exposure_pct:.1f}% < {enforce_above:g}%"
                )
            count_gate_on = max_n > 0 and count_exposure_ok
            count_hard_hit = (not held) and count_gate_on and sector_count >= max_n
            if count_hard_hit or weight_after > hard:
                why = (
                    f"SECTOR_MAX_COUNT {sector_count}>={max_n}"
                    if count_hard_hit
                    else f"비중 {weight_after:.1f}% > {hard:g}%"
                )
                decision.action, decision.allowed = ACTION_REJECT, 0
                decision.reasons.append(
                    f"[Risk] {sector} 섹터 과노출({why})로 매수 기각 ({breakdown})"
                )
                if sync_status == STATUS_FALLBACK:
                    decision.reasons.append(f"[Risk] {STATUS_FALLBACK}")
                self._log(decision, label)
                return decision
            count_soft_hit = (
                (not held)
                and count_gate_on
                and soft_count < max_n
                and sector_count >= soft_count
            )
            weight_warn = weight_after > soft_pct
            if not soft:
                pass
            else:
                if weight_after > soft2:
                    scale = min(scale, 1 / 3)
                elif weight_warn:
                    scale = min(scale, 1 / 2)
                if count_soft_hit:
                    scale = min(scale, soft_scale)
                    decision.reasons.append(
                        f"[Risk] SECTOR_SOFT_COUNT {sector_count}>={soft_count} "
                        f"→ scale {soft_scale:g}x ({breakdown})"
                    )
            if scale < 1 and not any("SECTOR_SOFT_COUNT" in r for r in decision.reasons):
                decision.reasons.append(
                    f"[Risk] {state} (경고 {soft_pct:g}% · {breakdown}) "
                    f"→ 배정액 축소 scale={scale:.2f}"
                )
        allowed = int(amount * scale)

        # 2) 시황 연동 주식 비중 (다계좌 total_base)
        limit = self.exposure_limit(
            portfolio, markets, pending + [(code, allowed)], ext_positions=ext
        )
        decision.limit = limit
        room = int(limit.max_additional_buy - sum(a for _, a in pending))
        # pending 은 equity_value_all 에 아직 미포함이므로 여력에서 차감
        if room <= 0:
            decision.action, decision.allowed = ACTION_REJECT, 0
            decision.reasons.append(f"[Market] {limit.label} 도달 — 신규 매수 기각 (현금 비중 확보)")
            self._log(decision, label)
            return decision
        if allowed > room:
            decision.reasons.append(f"[Market] {limit.label} — 남은 여력 {room:,}원으로 축소")
            allowed = room
        # soft scale 후 hard 재검증 (섹터)
        if sector != "기타" and allowed > 0 and scale < 1:
            members2: dict[str, float] = {}
            for p in portfolio.positions.values():
                if _norm_sector(self.sector_of(p.code)) == sector:
                    members2[p.code] = members2.get(p.code, 0.0) + float(p.evaluation)
            if use_ext_sector:
                for ep in ext:
                    if _norm_sector(ep.sector) == sector and not str(ep.code).startswith("NAME:"):
                        members2[ep.code] = members2.get(ep.code, 0.0) + float(ep.eval_amount)
            for c, a in pending:
                if _norm_sector(self.sector_of(c)) == sector:
                    members2[c] = members2.get(c, 0.0) + float(a)
            value_chk = sum(members2.values()) + allowed
            weight_base2 = total_base if use_ext_sector else max(kiwoom_total, 1.0)
            weight_chk = value_chk / weight_base2 * 100.0
            hard = float(cfg["sector_hard_pct"])
            if weight_chk > hard:
                decision.action, decision.allowed = ACTION_REJECT, 0
                decision.reasons.append(
                    f"[Risk] {sector} 축소 후에도 비중 {weight_chk:.1f}% > {hard:g}% — 매수 기각"
                )
                self._log(decision, label)
                return decision
        decision.allowed = allowed
        decision.action = ACTION_SCALE if allowed < amount else ACTION_ALLOW
        self._log(decision, label)
        return decision

    def _log(self, d: RiskDecision, label: str) -> None:
        head = f"{d.action} {label} 요청 {d.requested:,}원 → 허용 {d.allowed:,}원"
        tail = f" | {d.message}" if d.reasons else ""
        _emit(logging.WARNING if d.action != ACTION_ALLOW else logging.INFO, head + tail)

    # -- 리밸런싱 -----------------------------------------------------------

    def plan_rebalance(
        self,
        portfolio: Portfolio,
        markets: dict[str, Any],
        *,
        already_selling: dict[str, int] | None = None,
        score_by_code: dict[str, int] | None = None,
        ext_positions: list[ExternalPosition] | None = None,
    ) -> RebalancePlan:
        """시황 한도·섹터 hard 초과분 매도 제안 — 키움 보유만 청산 대상."""
        already_selling = already_selling or {}
        score_by_code = score_by_code or {}
        ext, sync_status = self._resolve_external(ext_positions)
        kiwoom_total, ext_eval_total, total_base, equity_value_all = self._asset_bases(portfolio, ext)
        limit = self.exposure_limit(portfolio, markets, ext_positions=ext)
        assets = int(total_base)
        equity = int(equity_value_all)
        target = int(total_base * limit.limit_pct / 100)
        excess = equity - target - sum(already_selling.values())
        plan = RebalancePlan(limit, assets, equity, target, max(0, excess), external_sync_status=sync_status)
        if not self.enabled or not self.cfg.get("rebalance_enabled", True) or assets <= 0:
            return plan
        min_excess_pct = float(self.cfg.get("rebalance_min_excess_pct", 2.0))
        min_excess_won = assets * min_excess_pct / 100.0
        if excess >= min_excess_won:
            self._append_equity_rebalance_sells(
                plan, portfolio, already_selling, score_by_code, remaining=excess
            )
        elif bool(self.cfg.get("rebalance_sector_excess_enabled", True)):
            self._append_sector_rebalance_sells(
                plan,
                portfolio,
                already_selling,
                score_by_code,
                ext=ext,
                total_base=total_base,
                kiwoom_total=kiwoom_total,
            )
        # 안전장치: 타사 코드가 실수로 들어오면 제거
        plan.sells = [s for s in plan.sells if s.code in portfolio.positions]
        _emit(
            logging.WARNING,
            plan.headline + " → " + (", ".join(f"{s.name} {s.qty:,}주" for s in plan.sells) or "매도 대상 없음"),
        )
        return plan

    def _protect_ret_bp(self) -> int:
        protect_ret_pct = float(self.cfg.get("rebalance_protect_return_pct", -3.0))
        return int(protect_ret_pct * 100)

    def _is_protected_holding(self, p: Position, score: int) -> bool:
        protect_score = int(self.cfg.get("rebalance_protect_score", 60))
        ret_bp = p.return_bp
        return (
            score >= protect_score
            and ret_bp is not None
            and ret_bp > self._protect_ret_bp()
        )

    def _append_equity_rebalance_sells(
        self,
        plan: RebalancePlan,
        portfolio: Portfolio,
        already_selling: dict[str, int],
        score_by_code: dict[str, int],
        *,
        remaining: float,
    ) -> None:
        min_sell_krw = float(self.cfg.get("rebalance_min_sell_krw", 100000) or 0)
        candidates = []
        for p in portfolio.positions.values():
            if p.code in already_selling or p.price <= 0 or p.qty <= 0:
                continue
            score = _score_for_liquidation(p.code, score_by_code)
            if self._is_protected_holding(p, score):
                continue
            candidates.append(p)
        candidates.sort(key=lambda p: _liquidation_key(p, _score_for_liquidation(p.code, score_by_code)))
        left = float(remaining)
        for p in candidates:
            if left <= 0:
                break
            qty = min(p.qty, math.ceil(left / p.price))
            sell_amt = qty * p.price
            if min_sell_krw > 0 and sell_amt < min_sell_krw:
                plan.skipped_dust += 1
                continue
            score = _score_for_liquidation(p.code, score_by_code)
            ret = "수익률 미확인" if p.return_bp is None else f"수익률 {p.return_bp / 100:+.2f}%"
            plan.sells.append(
                RebalanceSell(
                    p.code,
                    p.name,
                    qty,
                    p.price,
                    p.return_bp,
                    f"현금 비중 리밸런싱 ({ret} · 점수 {score} 하위 순)",
                )
            )
            left -= sell_amt

    def _append_sector_rebalance_sells(
        self,
        plan: RebalancePlan,
        portfolio: Portfolio,
        already_selling: dict[str, int],
        score_by_code: dict[str, int],
        *,
        ext: list[ExternalPosition],
        total_base: float,
        kiwoom_total: float = 0.0,
    ) -> None:
        """섹터 hard 초과 트리밍 — 기본은 키움만, sector_include_external 시 다계좌 합산. 매도는 키움만."""
        use_ext_sector = bool(self.cfg.get("sector_include_external", False))
        assets = float(total_base) if use_ext_sector else max(float(kiwoom_total or 0), 1.0)
        if assets <= 0:
            return
        hard = float(self.cfg.get("sector_hard_pct", 30.0))
        min_excess_pct = float(self.cfg.get("rebalance_min_excess_pct", 2.0))
        groups: dict[str, list[Position]] = {}
        ext_by_sector: dict[str, float] = {}
        for p in portfolio.positions.values():
            if p.code in already_selling or p.price <= 0 or p.qty <= 0:
                continue
            try:
                sector = _norm_sector(self.sector_of(p.code))
            except Exception:
                sector = "기타"
            if sector == "기타":
                continue
            groups.setdefault(sector, []).append(p)
        if use_ext_sector:
            for ep in ext:
                sector = _norm_sector(ep.sector)
                if sector == "기타" or str(ep.code).startswith("NAME:"):
                    continue
                ext_by_sector[sector] = ext_by_sector.get(sector, 0.0) + float(ep.eval_amount)

        for sector, positions in groups.items():
            kiwoom_val = float(sum(p.evaluation for p in positions))
            sector_value = kiwoom_val + (float(ext_by_sector.get(sector, 0.0)) if use_ext_sector else 0.0)
            sector_pct = sector_value / assets * 100.0
            if sector_pct < hard + min_excess_pct:
                continue
            sector_already = float(
                sum(int(already_selling.get(code, 0) or 0) for code in {p.code for p in positions})
            )
            sector_excess_won = sector_value - (assets * hard / 100.0) - sector_already
            if sector_excess_won < assets * min_excess_pct / 100.0:
                continue
            min_sell_krw = float(self.cfg.get("rebalance_min_sell_krw", 100000) or 0)
            candidates = []
            protected_n = 0
            for p in positions:
                score = _score_for_liquidation(p.code, score_by_code)
                if self._is_protected_holding(p, score):
                    protected_n += 1
                    continue
                candidates.append(p)
            if not candidates:
                if protected_n:
                    _emit(
                        logging.WARNING,
                        f"섹터 비중 초과({sector}:{sector_pct:.1f}%>{hard:.0f}%) "
                        f"이나 전 종목 보호 — 강제 매도 생략",
                    )
                continue
            candidates.sort(
                key=lambda p: _liquidation_key(p, _score_for_liquidation(p.code, score_by_code))
            )
            remaining = sector_excess_won
            for p in candidates:
                if remaining <= 0:
                    break
                qty = min(p.qty, math.ceil(remaining / p.price))
                sell_amt = qty * p.price
                if min_sell_krw > 0 and sell_amt < min_sell_krw:
                    plan.skipped_dust += 1
                    continue
                plan.sells.append(
                    RebalanceSell(
                        p.code,
                        p.name,
                        qty,
                        p.price,
                        p.return_bp,
                        f"섹터 비중 초과({sector}:{sector_pct:.1f}%>{hard:.0f}%)",
                    )
                )
                remaining -= sell_amt


def _score_for_liquidation(code: str, score_by_code: dict[str, int] | None) -> int:
    """점수 미제공 시 중립 50 (저점수·손실 우선 청산과 맞춤)."""
    if not score_by_code or code not in score_by_code:
        return 50
    try:
        return int(score_by_code[code])
    except (TypeError, ValueError):
        return 50


def _liquidation_key(p: Position, score: int = 50) -> tuple:
    """청산 우선순위: 점수 낮은 순 → 수익률 낮은 순 → 평가금 큰 순 → 코드."""
    ret = p.return_bp if p.return_bp is not None else 0
    return (int(score), int(ret), -int(p.evaluation), str(p.code))


def risk_manager() -> PortfolioRiskManager:
    """설정을 매번 새로 읽는 기본 인스턴스 (settings 변경 즉시 반영)."""
    return PortfolioRiskManager()
