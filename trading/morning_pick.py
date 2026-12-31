"""오전 매수 후보 — 장중(기본 09:30) 조건검색 종목을 그 시점 시세·수급으로 새로 채점해 매수 후보를 보낸다.

  전날 '내일의 매수 후보(pick)' 목록과 비교하지 않는다 — 매번 조건검색 → analyze(run_pick) 로 새로 선정.
  run_morning(host, ...) : run_pick 결과를 판정 · 매수 추천 우선 재순위
판정: NEUTRAL_MIN(45)점 미만 [SKIP] 매수 제외 · 하방 주포 추세 [WATCH] 관망 ·
      ok_min_score(기본 POSITIVE_MIN 60, 약세장 시 +bonus)점 이상 [OK] 매수 추천 · 그 외 [WATCH] 관망
시초가 갭 ≥ entry_guard.gap_pct 인 [OK] 종목은 즉시 매수 대신 pending_gap_queue 로 보류.
수급은 장중 잠정치(당일 누적)라 장 마감 후 확정치와 다를 수 있다.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from trading.gap_queue import classify_by_gap, enqueue, format_gap_filter_report, gap_pct
from trading.kiwoom_tr_manager import FlowData
from trading.nextday_pick import (
    _evaluate_regime,
    _filter_header_lines,
    _pick_filter_cfg,
    _rank_key,
    candidate_block,
    effective_ok_min_score,
    effective_top_n,
    format_seq_scan_summary,
    hit_tag,
    run_pick,
    _norm_code,
)
from trading.smart_score import SmartScore
from trading.swap_rebalance import BuyRow, propose_rebalance_swaps
from utils.condition_names import condition_label
from utils.tg_format import NEUTRAL_MIN, POSITIVE_MIN, bold, esc, italic


@dataclass
class MorningItem:
    data: FlowData
    score: SmartScore
    gap_pct: float = 0.0
    gap_deferred: bool = False
    ok_min_score: int = POSITIVE_MIN
    ok_relaxed: bool = False
    continuity_tag: str = ""
    hit_seqs: list[str] = field(default_factory=list)
    us_sector: dict = field(default_factory=dict)

    @property
    def verdict(self) -> tuple[str, str]:
        """(태그, 판정)."""
        total = self.score.total
        if total < NEUTRAL_MIN:
            return "[SKIP]", "매수 제외"
        if self.score.downtrend:
            return "[WATCH]", "관망 (하방 주포 추세)"
        if total >= self.ok_min_score:
            note = " · 미국 강세로 추천 기준 완화" if self.ok_relaxed else ""
            if self.gap_deferred:
                return "[GAP]", f"갭 대기 (시초가 {self.gap_pct:+.2f}%){note}"
            return "[OK]", f"매수 추천{note}"
        return "[WATCH]", "관망"

    @property
    def recommended(self) -> bool:
        return self.verdict[0] == "[OK]"


@dataclass
class MorningResult:
    cond_seq: str
    cond_name: str = ""
    found: int = 0
    items: list[MorningItem] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: int = 0
    top_n: int = 3
    run_at: datetime = field(default_factory=datetime.now)
    gap_deferred: list[tuple[MorningItem, float]] = field(default_factory=list)
    swap_lines: list[str] = field(default_factory=list)
    excluded_held: list[str] = field(default_factory=list)
    excluded_sector: list[str] = field(default_factory=list)
    event_warnings: list[str] = field(default_factory=list)
    regime_note: str = ""
    ok_min_score: int = POSITIVE_MIN
    markets: dict = field(default_factory=dict)
    seqs: list[str] = field(default_factory=list)
    seq_stats: list[dict] = field(default_factory=list)
    unique_n: int = 0
    analyzed_n: int = 0
    dropped_by_cap: int = 0
    multi_hit_n: int = 0
    hit_seqs: dict[str, list[str]] = field(default_factory=dict)
    us_regime: str = "SIDEWAYS"
    us_weight: float = 0.0
    us_sectors_ok: int = 0
    us_sectors_total: int = 0
    us_sectors_fallback: int = 0
    us_as_of: str = ""
    us_sector_by_code: dict[str, dict] = field(default_factory=dict)
    cond_hits_raw: int = 0
    cond_hits_unique: int = 0


def _sort_key(item: MorningItem) -> tuple:
    return (item.recommended, *_rank_key((item.data, item.score), us_meta=item.us_sector or None))


_HISTORY_DIR = Path(__file__).resolve().parent.parent / "logs" / "nextday_pick"
_PICK_HISTORY = _HISTORY_DIR / "pick_history.jsonl"
_MORNING_HISTORY = _HISTORY_DIR / "morning_history.jsonl"
_MORNING_LOCK = threading.Lock()


def _morning_cfg() -> dict:
    try:
        from trading.nextday_pick import _nextday_cfg

        return _nextday_cfg()
    except Exception:
        return {}


def _recent_nextday_codes(*, path: Path | None = None, now: datetime | None = None) -> set[str] | None:
    """최근 3일 이내 마지막 nextday 스냅샷 종목코드. 없거나 실패하면 None."""
    target = path or _PICK_HISTORY
    now = now or datetime.now()
    try:
        if not target.is_file():
            return None
        latest = None
        for line in target.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            mode = str(row.get("mode") or "nextday")
            if mode not in ("nextday", ""):
                continue
            latest = row
        if not latest:
            return None
        raw_at = str(latest.get("run_at") or "")
        try:
            run_at = datetime.fromisoformat(raw_at)
        except ValueError:
            return None
        if now - run_at > timedelta(days=3):
            return None
        codes = set()
        for item in latest.get("picks") or []:
            if isinstance(item, dict) and item.get("code"):
                codes.add(str(item["code"]).strip())
        return codes
    except Exception as exc:
        print(f"[morning] 전일 장후 스냅샷 조회 실패: {exc}", flush=True)
        return None


def _attach_continuity_tags(items: list[MorningItem], *, enabled: bool = True, path: Path | None = None) -> None:
    if not enabled:
        return
    codes = _recent_nextday_codes(path=path)
    if codes is None:
        return
    for item in items:
        code = str(item.data.stk_cd or "").strip()
        item.continuity_tag = "전일연속" if code in codes else "신규포착"


def _append_morning_history(result: MorningResult, *, path: Path | None = None, cfg: dict | None = None) -> None:
    cfg = cfg or _morning_cfg()
    if not bool(cfg.get("morning_history_log_enabled", True)):
        return
    target = path or _MORNING_HISTORY
    try:
        row = {
            "ts": result.run_at.isoformat(timespec="seconds"),
            "mode": "morning",
            "seqs": list(result.seqs),
            "seq_stats": list(result.seq_stats),
            "unique_n": result.unique_n,
            "items": [
                {
                    "code": i.data.stk_cd,
                    "name": i.data.stk_nm,
                    "total": i.score.total,
                    "continuity_tag": i.continuity_tag,
                    "hit_seqs": list(i.hit_seqs),
                    "us_sector": dict(i.us_sector or {}),
                }
                for i in result.items
            ],
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False)
        with _MORNING_LOCK:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception as exc:
        print(f"[morning] 장전 이력 기록 실패: {exc}", flush=True)


def morning_us_ok_relax_pts(
    us_meta: dict | None,
    cfg: dict | None,
    *,
    score_total: int,
    ok_min: int,
    downtrend: bool,
) -> int:
    """미국 섹터·대표주가 같이 받쳐 줄 때만 오전 추천 기준을 최대 N점 낮춘다."""
    if downtrend or int(score_total) >= int(ok_min):
        return 0
    meta = us_meta or {}
    cfg = cfg or {}
    try:
        relax = max(0, int(cfg.get("us_morning_ok_relax_pts", 3)))
    except (TypeError, ValueError):
        relax = 3
    if relax <= 0 or int(score_total) < int(ok_min) - relax:
        return 0
    try:
        min_us = float(cfg.get("us_morning_ok_min_us_pct", 1.0))
    except (TypeError, ValueError):
        min_us = 1.0
    sector_raw = meta.get("sector_return_pct")
    if sector_raw is None:
        sector_raw = meta.get("us_return_pct")
    lead_raw = meta.get("lead_return_pct")
    if sector_raw is None or lead_raw is None:
        return 0
    try:
        sector_ret = float(sector_raw)
        lead_ret = float(lead_raw)
    except (TypeError, ValueError):
        return 0
    corr = str(meta.get("corr_strength") or "").strip()
    if sector_ret < min_us or lead_ret < 0 or corr not in {"상", "중"}:
        return 0
    return relax


def gap_from_flow(data: FlowData) -> float:
    """장중 FlowData 가격 시계열로 시초·현재 갭 추정 (prices[0]=당일, [1]=전일 종가)."""
    if len(data.prices) < 2:
        return 0.0
    return gap_pct(data.prices[0][1], data.prices[1][1])


def run_morning(
    host: str,
    cond_seq: str,
    top_n: int,
    *,
    require_today: bool = False,
    progress: Callable[[str], None] | None = None,
) -> MorningResult:
    """조건검색 → 종목별 analyze(지금 시세·당일 잠정 수급) → 판정·순위. require_today 면 휴장일에 MarketClosedError."""
    pick = run_pick(
        host,
        cond_seq,
        require_today=require_today,
        progress=progress,
        tag="morning",
        pick_mode="morning",
        top_n=top_n,
    )
    cfg = _pick_filter_cfg()
    _, bear = _evaluate_regime(pick.markets)
    ok_min = pick.ok_min_score or effective_ok_min_score(cfg, bear=bear)
    capped_n = pick.effective_top_n
    if capped_n is None:
        capped_n = effective_top_n(top_n, cfg, event_warnings=pick.event_warnings, bear=bear)

    result = MorningResult(
        cond_seq,
        pick.cond_name,
        pick.found,
        failed=list(pick.failed),
        skipped=pick.skipped,
        top_n=capped_n,
        excluded_held=list(pick.excluded_held),
        excluded_sector=list(pick.excluded_sector),
        event_warnings=list(pick.event_warnings),
        regime_note=pick.regime_note,
        ok_min_score=ok_min,
        markets=dict(pick.markets or {}),
        seqs=list(getattr(pick, "seqs", None) or []),
        seq_stats=list(getattr(pick, "seq_stats", None) or []),
        unique_n=int(getattr(pick, "unique_n", 0) or pick.cond_hits_unique or 0),
        analyzed_n=int(getattr(pick, "analyzed_n", 0) or len(pick.ranked)),
        dropped_by_cap=int(getattr(pick, "dropped_by_cap", 0) or 0),
        multi_hit_n=int(getattr(pick, "multi_hit_n", 0) or 0),
        hit_seqs=dict(getattr(pick, "hit_seqs", None) or {}),
        cond_hits_raw=int(getattr(pick, "cond_hits_raw", 0) or 0),
        cond_hits_unique=int(getattr(pick, "cond_hits_unique", 0) or 0),
        us_regime=str(getattr(pick, "us_regime", "") or "SIDEWAYS"),
        us_weight=float(getattr(pick, "us_weight", 0.0) or 0.0),
        us_sectors_ok=int(getattr(pick, "us_sectors_ok", 0) or 0),
        us_sectors_total=int(getattr(pick, "us_sectors_total", 0) or 0),
        us_sectors_fallback=int(getattr(pick, "us_sectors_fallback", 0) or 0),
        us_as_of=str(getattr(pick, "us_as_of", "") or ""),
        us_sector_by_code=dict(getattr(pick, "us_sector_by_code", None) or {}),
    )
    rank_cfg = _morning_cfg()
    raw = []
    for d, s in pick.ranked:
        us_meta = dict((getattr(pick, "us_sector_by_code", None) or {}).get(_norm_code(d.stk_cd)) or {})
        relax = morning_us_ok_relax_pts(
            us_meta,
            rank_cfg,
            score_total=s.total,
            ok_min=ok_min,
            downtrend=bool(s.downtrend),
        )
        raw.append(
            MorningItem(
                d,
                s,
                gap_pct=gap_from_flow(d),
                ok_min_score=ok_min - relax,
                ok_relaxed=relax > 0,
                hit_seqs=list((getattr(pick, "hit_seqs", None) or {}).get(d.stk_cd, [])),
                us_sector=us_meta,
            )
        )
    # [OK] 후보만 갭 분류 — 과열은 대기 큐 (약세장 시 ok_min 상향·미국 강세 완화 반영)
    ok_items = [i for i in raw if i.score.total >= i.ok_min_score and not i.score.downtrend]
    split = classify_by_gap(ok_items, gap_of=lambda i: i.gap_pct)
    kept_deferred = []
    for item, gap in split.deferred:
        us_ret = None
        try:
            raw = (item.us_sector or {}).get("us_return_pct")
            us_ret = None if raw is None else float(raw)
        except (TypeError, ValueError):
            us_ret = None
        allowed = False
        try:
            from trading.us_open_bias import gap_allows_for_code

            allowed = gap_allows_for_code(
                host, item.data.stk_cd, gap, now=result.run_at, us_return_pct=us_ret
            )
        except Exception as exc:
            print(f"[morning] 미국 섹터 갭 확인 실패: {exc}", flush=True)
        if allowed:
            split.immediate.append(item)
        else:
            kept_deferred.append((item, gap))
    split.deferred = kept_deferred
    deferred_codes = {i.data.stk_cd for i, _ in split.deferred}
    for item, g in split.deferred:
        item.gap_pct = g
        item.gap_deferred = True
        enqueue(
            item.data.stk_cd,
            name=item.data.stk_nm,
            gap=g,
            score=item.score.total,
            source="morning",
            now=result.run_at,
        )
    for item in raw:
        if item.data.stk_cd in deferred_codes:
            item.gap_deferred = True
    result.items = sorted(raw, key=_sort_key, reverse=True)
    result.gap_deferred = [(i, i.gap_pct) for i in result.items if i.gap_deferred]
    result.swap_lines = _swap_lines_for_morning(host, result)
    mcfg = _morning_cfg()
    try:
        _attach_continuity_tags(
            result.items,
            enabled=bool(mcfg.get("morning_continuity_tag_enabled", True)),
        )
    except Exception as exc:
        print(f"[morning] 연속성 태그 실패: {exc}", flush=True)
    _append_morning_history(result, cfg=mcfg)
    return result


def _swap_lines_for_morning(host: str, result: MorningResult) -> list[str]:
    """보유 대비 신규 추천 교체 후보 (매도 진단 없이 섹터 초과만 반영). 실패 시 빈 목록."""
    try:
        from trading.portfolio_manager import try_portfolio
        from trading.swap_rebalance import holdings_from_portfolio

        pf = try_portfolio(host, refresh=False)
        if pf is None:
            return []
        holdings = holdings_from_portfolio(pf, host=host)
        buys = [
            BuyRow(code=i.data.stk_cd, name=i.data.stk_nm, buy_score=i.score.total)
            for i in result.items
            if i.recommended or i.gap_deferred
        ][: max(result.top_n * 2, 6)]
        return propose_rebalance_swaps(holdings, buys).lines
    except Exception as exc:
        print(f"[morning] 교체 후보 산출 실패: {exc}", flush=True)
        return []


def morning_blocks(result: MorningResult) -> list[str]:
    """텔레그램 HTML 블록 목록 (이모지 없음)."""
    # PickResult 호환 헤더용 어댑터
    from trading.nextday_pick import PickResult

    adapter = PickResult(
        cond_seq=result.cond_seq,
        cond_name=result.cond_name,
        found=result.found,
        run_at=result.run_at,
        markets=result.markets,
        excluded_held=list(result.excluded_held),
        excluded_sector=list(result.excluded_sector),
        event_warnings=list(result.event_warnings),
        regime_note=result.regime_note,
        ok_min_score=result.ok_min_score,
        effective_top_n=result.top_n,
        seqs=list(result.seqs),
        seq_stats=list(result.seq_stats),
        unique_n=result.unique_n,
        analyzed_n=result.analyzed_n,
        dropped_by_cap=result.dropped_by_cap,
        multi_hit_n=result.multi_hit_n,
        cond_hits_raw=result.cond_hits_raw,
        cond_hits_unique=result.cond_hits_unique,
    )
    head = format_seq_scan_summary(result, title="장전추천", when=f"{result.run_at:%H:%M}")
    head += _filter_header_lines(adapter, title="장전 오전 추천", effective_n=result.top_n)
    head.append(italic(f"{result.run_at:%m/%d %H:%M} 기준 · {condition_label(result.cond_seq, result.cond_name)}"))
    if not result.found:
        return ["\n".join(head + ["조건검색 결과 종목이 없습니다."])]
    if not result.items:
        return ["\n".join(head + ["분석 가능한 종목이 없습니다."])]

    picks = [i for i in result.items if i.recommended][: result.top_n]
    rest = [i for i in result.items if i not in picks]
    counts = {
        tag: sum(i.verdict[0] == tag for i in result.items)
        for tag in ("[OK]", "[GAP]", "[WATCH]", "[SKIP]")
    }
    head.append(
        esc(
            f"조건검색 {result.found}종목 → 분석 {len(result.items)}"
            + (f" · 초과 제외 {result.skipped}" if result.skipped else "")
            + f" · [OK] {counts['[OK]']} · [GAP] {counts['[GAP]']} · [WATCH] {counts['[WATCH]']} · [SKIP] {counts['[SKIP]']}"
        )
    )
    head.append(
        italic(
            f"{result.run_at:%H:%M} 시세·당일 잠정 수급으로 새로 채점 · {result.ok_min_score}점↑ 추천 · "
            f"하방 주포는 관망 · {NEUTRAL_MIN}점 미만 제외 · 시초가 갭 과열은 대기 큐"
        )
    )
    deferred_labels = [(i.data.label, g) for i, g in result.gap_deferred]
    gap_report = format_gap_filter_report(
        total=len([i for i in result.items if i.score.total >= i.ok_min_score and not i.score.downtrend]),
        immediate_n=len(picks),
        deferred=deferred_labels,
        swaps=result.swap_lines or None,
    )
    blocks = ["\n".join(head), esc(gap_report)]
    if picks:
        blocks += [
            candidate_block(
                rank,
                i.data,
                i.score,
                hit_label=hit_tag(i.hit_seqs),
                continuity_tag=i.continuity_tag,
            )
            for rank, i in enumerate(picks, 1)
        ]
        for i in picks:
            if i.ok_relaxed:
                blocks.append(esc(f"> {i.data.label}: 미국 강세로 추천 기준을 낮췄습니다."))
    else:
        blocks.append(esc("> 지금 즉시 진입 추천 종목이 없습니다. (관망·갭 대기·제외)"))

    tail: list[str] = []
    if rest:
        tail.append(bold("관망·갭 대기·제외"))
        for i in rest:
            icon, verdict = i.verdict
            tag = f" [{i.continuity_tag}]" if i.continuity_tag else ""
            hits = hit_tag(i.hit_seqs)
            hit_txt = f" {hits}" if hits else ""
            tail.append(
                f"{icon} {esc(i.data.label)}{hit_txt}{tag} {bold(f'{i.score.total}점')} · {esc(verdict)}"
            )
    if result.failed:
        tail.append(f"[ERR] 조회 실패: {esc(', '.join(result.failed))}")
    tail.append(
        italic("수급은 장중 잠정치 · 매수 판단은 직접 확인 후 진행 (예: buy 종목 max 금액 · 상세: analyze 종목)")
    )
    blocks.append("\n".join(tail))
    if result.us_sector_by_code or result.us_as_of:
        from overseas.sector_map import format_us_sector_report

        report_items = picks or result.items[: result.top_n]
        rows = []
        for item in report_items:
            meta = dict(item.us_sector or {})
            if not meta:
                continue
            meta.setdefault("name", item.data.stk_nm)
            meta.setdefault("code", item.data.stk_cd)
            rows.append(meta)
        blocks.append(
            format_us_sector_report(
                rows,
                pick_mode="morning",
                weight=result.us_weight,
                sectors_ok=result.us_sectors_ok,
                sectors_total=result.us_sectors_total,
                sectors_fallback=result.us_sectors_fallback,
                as_of=result.us_as_of or result.run_at.strftime("%Y-%m-%d %H:%M"),
            )
        )
    return blocks
