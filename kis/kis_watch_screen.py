"""kis watch 스크리닝 — 키움 watch_screener 와 동일한 4조건 게이트 + KIS 종합점수.

전략:
  - 조건식: trading.watch_screener.evaluate_conditions (일봉 동일 규칙)
  - 일봉/채점: 한투 API (kis_chart_data · score_stock_kis)
  - 키움 로그인 시에는 screen_watchlist(키움 TR)로 조건·채점 후 주문만 KIS 에 맡길 수 있음
    (settings 없이 기본: 키움 로그인 되어 있으면 키움 스크리닝 우선)
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from kis.kis_chart_data import load_daily_frame_kis
from kis.kis_total import KisTotalItem, score_stock_kis
from trading.watch_screener import (
    CONDITION_HEADER,
    CONDITION_RULES,
    CONDITION_TEXT,
    MIN_BARS,
    ConditionHit,
    evaluate_conditions,
)
from trading.watchlist_manager import WatchItem
from utils.settings import get_watch_settings

QUERY_INTERVAL_SEC = 0.35


@dataclass
class KisWatchScreen:
    hits: list[ConditionHit] = field(default_factory=list)
    ranked: list[KisTotalItem] = field(default_factory=list)
    include_all: bool = False
    data_note: str = "차트·수급=한투 API · 조건=키움 watch 동일 4규칙"
    via_kiwoom: bool = False

    @property
    def passed(self) -> list[ConditionHit]:
        return [h for h in self.hits if h.passed]

    @property
    def unpassed(self) -> list[ConditionHit]:
        return [h for h in self.hits if not h.passed and not h.error]

    @property
    def errors(self) -> list[ConditionHit]:
        return [h for h in self.hits if h.error]

    def signals_of(self, code: str) -> list[str]:
        return next((h.signals for h in self.hits if h.code == code), [])


def _kiwoom_host() -> str | None:
    try:
        from utils import session

        host = session.get_host_url()
        if host and session.is_logged_in():
            return host
    except Exception:
        pass
    return None


def filter_watchlist_conditions_kis(
    items: list[WatchItem],
    progress: Callable[[str], None] | None = None,
) -> list[ConditionHit]:
    hits: list[ConditionHit] = []
    for idx, item in enumerate(items, 1):
        if idx > 1:
            time.sleep(QUERY_INTERVAL_SEC)
        hit = ConditionHit(item.code, item.name)
        try:
            daily = load_daily_frame_kis(item.code)
            hit.daily = daily
            if daily is None or daily.empty or len(daily) < MIN_BARS:
                n = 0 if daily is None or daily.empty else len(daily)
                hit.error = f"일봉 데이터 부족 ({n}일)"
            else:
                hit.signals, hit.misses = evaluate_conditions(daily)
        except Exception as exc:
            hit.error = f"일봉 조회 실패: {exc}"
        hits.append(hit)
        if progress and idx % 10 == 0 and idx < len(items):
            progress(f"[kis watch] 조건검색 {idx}/{len(items)} 종목 완료")
    return hits


def screen_watchlist_kis(
    items: list[WatchItem],
    *,
    include_all: bool = False,
    progress: Callable[[str], None] | None = None,
    prefer_kiwoom: bool = True,
) -> KisWatchScreen:
    """조건 통과(또는 include_all) 종목을 KIS 종합점수로 채점."""
    if prefer_kiwoom:
        host = _kiwoom_host()
        if host:
            try:
                from trading.watch_screener import screen_watchlist

                if progress:
                    progress("[kis watch] 키움 로그인 감지 — 조건·채점은 키움 TR (주문만 한투)")
                kw = screen_watchlist(
                    host,
                    items,
                    include_all=include_all,
                    progress=progress,
                    source="관심종목",
                    log_source=None,
                )
                ranked: list[KisTotalItem] = []
                # 키움 TotalItem → 주문/표시용으로 점수만 재사용하기 어렵므로
                # 통과 종목을 KIS 로 다시 채점해 게이트는 키움, 점수는 한투 종합으로 맞춤
                targets = [h for h in kw.hits if not h.error and (include_all or h.passed)]
                for idx, hit in enumerate(targets, 1):
                    if idx > 1:
                        time.sleep(QUERY_INTERVAL_SEC)
                    scored = score_stock_kis(hit.code, hit.name)
                    if isinstance(scored, KisTotalItem):
                        ranked.append(scored)
                    if progress and idx % 10 == 0 and idx < len(targets):
                        progress(f"[kis watch] KIS 채점 {idx}/{len(targets)}")
                ranked.sort(key=lambda i: i.total, reverse=True)
                return KisWatchScreen(
                    hits=kw.hits,
                    ranked=ranked,
                    include_all=include_all,
                    data_note="조건=키움 TR · 종합점수=한투 API (하이브리드)",
                    via_kiwoom=True,
                )
            except Exception as exc:
                if progress:
                    progress(f"[kis watch] 키움 스크리닝 실패 → 한투 일봉 조건으로 전환: {exc}")

    screen = KisWatchScreen(include_all=include_all)
    screen.hits = filter_watchlist_conditions_kis(items, progress)
    targets = [h for h in screen.hits if not h.error and (include_all or h.passed)]
    if progress and targets:
        progress(
            f"[kis watch] 조건 통과 {len(screen.passed)}/{len(items)} → {len(targets)}종목 KIS 종합점수"
        )
    for idx, hit in enumerate(targets, 1):
        if idx > 1:
            time.sleep(QUERY_INTERVAL_SEC)
        scored = score_stock_kis(hit.code, hit.name)
        if isinstance(scored, KisTotalItem):
            screen.ranked.append(scored)
        if progress and idx % 10 == 0 and idx < len(targets):
            progress(f"[kis watch] 채점 {idx}/{len(targets)}")
    screen.ranked.sort(key=lambda i: i.total, reverse=True)
    return screen


def format_kis_watch_recm(screen: KisWatchScreen) -> str:
    from trading.report_format import SEP, section_title
    from trading.watch_screener import signal_text
    from utils.tg_format import bold

    min_score = get_watch_settings()["min_score"]
    top_n = get_watch_settings()["top_n"]
    lines = [
        *section_title(1, "kis watch recm"),
        f"* 게이트: 키움 watch 동일 4조건 ({CONDITION_HEADER})",
        f"* 데이터: {screen.data_note}",
        f"* 매수 하한: watchlist.min_score={min_score}점",
        f"* 조건 통과 {len(screen.passed)}/{len(screen.hits)} · 채점 {len(screen.ranked)}",
        SEP,
    ]
    if not screen.ranked:
        lines.append("조건을 통과한 관심종목이 없습니다. (미통과는 kis watch analyze)")
    else:
        for i, item in enumerate(screen.ranked[: max(top_n, 10)], 1):
            sig = signal_text(screen.signals_of(item.data.stk_cd))
            tag = " · buy후보" if item.total >= min_score else ""
            lines.append(f"{i}. {item.data.label} — {item.total}점 ({sig}){tag}")
    if screen.unpassed and not screen.include_all:
        lines.append("")
        lines.append(bold(f"조건 미통과 {len(screen.unpassed)}종목") + f" — {CONDITION_TEXT}")
        for h in screen.unpassed[:15]:
            lines.append(f"* {h.label}: {h.miss_brief}")
        if len(screen.unpassed) > 15:
            lines.append(f"* ... 외 {len(screen.unpassed) - 15}종목")
        for r in CONDITION_RULES:
            lines.append(f"> {r}")
    return "\n".join(lines)


def format_kis_watch_analyze(screen: KisWatchScreen) -> str:
    from trading.report_format import SEP, section_title
    from trading.watch_screener import signal_text

    min_score = get_watch_settings()["min_score"]
    lines = [
        *section_title(1, "kis watch analyze (전 종목)"),
        f"* 데이터: {screen.data_note}",
        f"* watchlist.min_score={min_score}",
        SEP,
    ]
    by_code = {h.code: h for h in screen.hits}
    if not screen.ranked and not screen.hits:
        return "\n".join(lines + ["관심종목이 비어 있습니다."])
    shown = {i.data.stk_cd for i in screen.ranked}
    for i, item in enumerate(screen.ranked, 1):
        hit = by_code.get(item.data.stk_cd)
        sig = signal_text(hit.signals if hit else [])
        lines.append(f"{i}. {item.data.label} — 종합 {item.total}점 · {sig or '조건 미통과'}")
    for h in screen.hits:
        if h.code in shown:
            continue
        if h.error:
            lines.append(f"* {h.label} — {h.error}")
        else:
            lines.append(f"* {h.label} — 채점 실패/제외 · {h.miss_brief}")
    return "\n".join(lines)
