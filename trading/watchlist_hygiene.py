"""관심종목 하이진 — 룰 기반 사전 필터 + Gemini 제안 (주문 없음).

보호(보유·auto_stop·gap_queue) 종목은 PRUNE 금지.
저점수·장기 미진입·상한 초과는 결정론적 PRUNE 후보.
Gemini 장애·쿼터 초과 시 hygiene_fallback_on_ai_error 이면 rule-fallback 결과 반환.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from trading.portfolio_advisor import AdvisorResult
from trading.watchlist_manager import DEFAULT_GROUP, WatchItem, days_since_added, manager
from utils.formatters import normalize_stk_cd
from utils.gemini import extract_text, is_quota_error, last_model_used, post_gemini_async

LOG = "[watch-hygiene]"
_ACTIONS = {"KEEP", "PRUNE", "WATCH"}

_HYGIENE_PROMPT = """당신은 국내 주식 운용역입니다. 관심종목 목록을 정리하세요.
수익률 극대화를 위해 노이즈 종목을 줄이고 관찰 가치가 있는 종목만 남깁니다.

각 종목에 대해 action 하나만 고르세요:
- KEEP: 계속 관심 유지 (테마·모멘텀·점수 여지)
- PRUNE: 목록에서 제거 권고 (테시스 약함·중복·방치)
- WATCH: 일단 유지하되 우선순위 낮음

규칙:
- 주어진 JSON만 근거. 없는 뉴스·실적을 지어내지 않는다.
- protected=true 인 종목은 반드시 KEEP.
- rule_hint=PRUNE 인 종목은 원칙적으로 PRUNE (강한 근거가 있을 때만 KEEP/WATCH).
- 한국어 reason 40자 이내. 이모지 금지.
- 입력 codes 를 빠짐없이 JSON 배열로 반환: [{"code":"...","action":"KEEP|PRUNE|WATCH","reason":"..."}]
"""

_RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "action": {"type": "STRING", "enum": list(_ACTIONS)},
            "reason": {"type": "STRING"},
        },
        "required": ["code", "action", "reason"],
    },
}

_lock = threading.Lock()
_expires = 0.0
_token = 0
_timer: threading.Timer | None = None
_pending = None  # HygienePending | None


@dataclass
class HygieneDecision:
    code: str
    name: str
    action: str
    reason: str
    score: int | None = None
    days: int = 0

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code


@dataclass
class HygieneResult:
    group: str
    decisions: list[HygieneDecision] = field(default_factory=list)
    skipped: str = ""
    model: str = ""
    removed: list[str] = field(default_factory=list)
    protected_count: int = 0
    total_items: int = 0
    max_names: int = 40

    @property
    def prunes(self) -> list[HygieneDecision]:
        return [d for d in self.decisions if d.action == "PRUNE"]

    @property
    def is_rule_fallback(self) -> bool:
        return self.model == "rule-fallback"


@dataclass
class HygienePending:
    group: str
    prunes: list[HygieneDecision] = field(default_factory=list)


def _protected_codes(host: str | None = None, cfg: dict | None = None) -> set[str]:
    """보유·auto_stop·gap_queue 대기 종목 합집합."""
    from utils.settings import get_watch_settings

    cfg = cfg or get_watch_settings()
    out: set[str] = set()
    if bool(cfg.get("hygiene_protect_held", True)):
        try:
            from trading.portfolio_manager import get_portfolio
            from utils import session

            h = host or session.get_host_url()
            if h:
                portfolio = get_portfolio(h, refresh=True)
                out |= {normalize_stk_cd(c) for c in portfolio.positions}
        except Exception as exc:
            print(f"{LOG} 보유 보호 조회 생략: {exc}", flush=True)
        try:
            from trading.auto_stop import registered_codes

            out |= {normalize_stk_cd(c) for c in registered_codes()}
        except Exception as exc:
            print(f"{LOG} auto_stop 보호 조회 생략: {exc}", flush=True)
    if bool(cfg.get("hygiene_protect_gap_queue", True)):
        try:
            from trading import gap_queue

            out |= {
                normalize_stk_cd(i.code)
                for i in gap_queue.list_items(active_only=True)
                if i.code
            }
        except Exception as exc:
            print(f"{LOG} gap_queue 보호 조회 생략: {exc}", flush=True)
    return {c for c in out if c}


def _load_score_map(codes: set[str]) -> dict[str, int]:
    """signal_log 최신 종합점수 (없으면 키 없음)."""
    scores: dict[str, int] = {}
    if not codes:
        return scores
    try:
        from trading.signal_log import SCORE_SOURCES, load_signals

        for row in reversed(load_signals()):
            code = normalize_stk_cd(str(row.get("code") or ""))
            if not code or code not in codes or code in scores:
                continue
            if str(row.get("source") or "") not in SCORE_SOURCES:
                continue
            try:
                scores[code] = int(float(row.get("total") or 0))
            except (TypeError, ValueError):
                continue
    except Exception as exc:
        print(f"{LOG} 점수 로드 생략: {exc}", flush=True)
    return scores


def build_rule_hygiene_decisions(
    items: list[WatchItem],
    scores: dict[str, int],
    protected: set[str],
    cfg: dict,
    *,
    now: datetime | None = None,
) -> list[HygieneDecision]:
    """결정론적 KEEP/PRUNE. 보호 종목은 무조건 KEEP."""
    now = now or datetime.now()
    try:
        prune_below = max(0, int(cfg.get("prune_below_score", 40)))
    except (TypeError, ValueError):
        prune_below = 40
    try:
        max_names = max(1, int(cfg.get("hygiene_max_names", 40)))
    except (TypeError, ValueError):
        max_names = 40
    try:
        stale_days = max(0, int(cfg.get("hygiene_stale_days", 14)))
    except (TypeError, ValueError):
        stale_days = 14

    protected = {normalize_stk_cd(c) for c in protected}
    by_code: dict[str, HygieneDecision] = {}
    prune_codes: set[str] = set()

    for item in items:
        code = normalize_stk_cd(item.code)
        days = days_since_added(item, now=now)
        score = scores.get(code)
        if code in protected:
            by_code[code] = HygieneDecision(
                code, item.name, "KEEP", "보유/대기 보호", score=score, days=days
            )
            continue
        if score is not None and score < prune_below and days >= stale_days:
            by_code[code] = HygieneDecision(
                code,
                item.name,
                "PRUNE",
                f"점수 {score}점 / {days}일 경과",
                score=score,
                days=days,
            )
            prune_codes.add(code)
        else:
            reason = f"점수 {score}점" if score is not None else "점수 미확인 · 유지"
            by_code[code] = HygieneDecision(
                code, item.name, "KEEP", reason, score=score, days=days
            )

    # 상한 초과: 보호·이미 PRUNE 제외 후 하위 점수·장기 미진입 순으로 추가 PRUNE
    if len(items) > max_names:
        need = len(items) - max_names
        extra = max(0, need - len(prune_codes))
        if extra:
            candidates: list[tuple[int, int, WatchItem]] = []
            for item in items:
                code = normalize_stk_cd(item.code)
                if code in protected or code in prune_codes:
                    continue
                days = days_since_added(item, now=now)
                # 점수 미확인은 prune_below 로 취급해 중간 우선순위
                sc = scores.get(code, prune_below)
                candidates.append((sc, -days, item))
            candidates.sort(key=lambda x: (x[0], x[1]))
            for sc, neg_days, item in candidates[:extra]:
                code = normalize_stk_cd(item.code)
                days = -neg_days
                by_code[code] = HygieneDecision(
                    code,
                    item.name,
                    "PRUNE",
                    f"상한초과 · 점수 {sc}점 / {days}일 경과",
                    score=scores.get(code),
                    days=days,
                )
                prune_codes.add(code)

    return [by_code[normalize_stk_cd(i.code)] for i in items if normalize_stk_cd(i.code) in by_code]


def _payload(
    items: list[WatchItem],
    *,
    scores: dict[str, int],
    protected: set[str],
    rule_by: dict[str, HygieneDecision],
    prune_below: int,
    max_names: int,
) -> dict:
    rows = []
    for i in items[: max(max_names * 2, max_names)]:
        code = normalize_stk_cd(i.code)
        rule = rule_by.get(code)
        rows.append(
            {
                "code": code,
                "name": i.name,
                "added_at": (i.added_at or "")[:10],
                "days": days_since_added(i),
                "score": scores.get(code),
                "protected": code in protected,
                "rule_hint": rule.action if rule else "KEEP",
            }
        )
    return {
        "group": "watchlist",
        "prune_hint_score": prune_below,
        "max_names": max_names,
        "items": rows,
    }


def _review_sync(data: dict, timeout: float = 60.0) -> AdvisorResult:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    async def _call():
        body = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": _HYGIENE_PROMPT
                            + "\n[관심종목]\n"
                            + json.dumps(data, ensure_ascii=False)
                        }
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
                "responseSchema": _RESPONSE_SCHEMA,
            },
        }
        payload, error = await post_gemini_async(
            body, log_tag="watch-hygiene", timeout=timeout, rounds=1
        )
        if error:
            return AdvisorResult(
                skipped=error if is_quota_error(error) else f"AI 실패 ({error[:60]})"
            )
        text, err = extract_text(payload)
        if err:
            return AdvisorResult(skipped=f"AI 응답 오류 ({err[:60]})")
        try:
            rows = json.loads(text or "[]")
        except json.JSONDecodeError as exc:
            return AdvisorResult(skipped=f"JSON 파싱 실패 ({exc})")
        return AdvisorResult(
            bullets=[json.dumps(rows, ensure_ascii=False)], model=last_model_used() or ""
        )

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(asyncio.wait_for(_call(), timeout + 5))
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(asyncio.wait_for(_call(), timeout + 5))).result()


def _merge_ai_with_rules(
    items: list[WatchItem],
    rule_decisions: list[HygieneDecision],
    ai_rows: list,
    protected: set[str],
    scores: dict[str, int],
) -> list[HygieneDecision]:
    rule_by = {d.code: d for d in rule_decisions}
    ai_by: dict[str, tuple[str, str]] = {}
    for row in ai_rows if isinstance(ai_rows, list) else []:
        if not isinstance(row, dict):
            continue
        code = normalize_stk_cd(str(row.get("code") or ""))
        action = str(row.get("action") or "").strip().upper()
        if not code or action not in _ACTIONS:
            continue
        ai_by[code] = (action, str(row.get("reason") or "")[:60])

    out: list[HygieneDecision] = []
    for item in items:
        code = normalize_stk_cd(item.code)
        days = days_since_added(item)
        score = scores.get(code)
        if code in protected:
            out.append(
                HygieneDecision(code, item.name, "KEEP", "보유/대기 보호", score=score, days=days)
            )
            continue
        rule = rule_by.get(code)
        if code in ai_by:
            action, reason = ai_by[code]
            # 룰 PRUNE 은 노이즈 제거 우선 — AI KEEP/WATCH 보다 우선
            if rule and rule.action == "PRUNE" and action != "PRUNE":
                out.append(rule)
            else:
                out.append(
                    HygieneDecision(code, item.name, action, reason or "AI", score=score, days=days)
                )
        elif rule:
            out.append(rule)
        else:
            out.append(
                HygieneDecision(code, item.name, "KEEP", "기본 유지", score=score, days=days)
            )
    return out


def run_hygiene(
    group: str = DEFAULT_GROUP,
    *,
    progress=None,
    host: str | None = None,
) -> HygieneResult:
    from utils.settings import get_watch_settings

    cfg = get_watch_settings()
    mode = str(cfg.get("hygiene", "propose") or "off").lower()
    result = HygieneResult(
        group=group,
        max_names=int(cfg.get("hygiene_max_names", 40)),
    )
    if mode == "off":
        result.skipped = "설정 off (watchlist.hygiene)"
        return result
    items = manager.items(group)
    result.total_items = len(items)
    if not items:
        result.skipped = "관심종목 없음"
        return result

    protected = _protected_codes(host, cfg)
    result.protected_count = sum(1 for i in items if normalize_stk_cd(i.code) in protected)
    scores = _load_score_map({normalize_stk_cd(i.code) for i in items})
    rule_decisions = build_rule_hygiene_decisions(items, scores, protected, cfg)
    rule_by = {d.code: d for d in rule_decisions}

    if progress:
        progress(
            f"[watch hygiene] 룰 사전판정 완료 "
            f"(보호 {result.protected_count} · PRUNE후보 {sum(1 for d in rule_decisions if d.action == 'PRUNE')})"
        )

    data = _payload(
        items,
        scores=scores,
        protected=protected,
        rule_by=rule_by,
        prune_below=int(cfg.get("prune_below_score", 40)),
        max_names=int(cfg.get("hygiene_max_names", 40)),
    )
    if progress:
        progress(f"[watch hygiene] AI 정리 검토 중 ({len(items)}종목 · {mode})")

    fallback = bool(cfg.get("hygiene_fallback_on_ai_error", True))
    try:
        raw = _review_sync(data)
    except Exception as exc:
        raw = AdvisorResult(skipped=f"AI 예외 ({type(exc).__name__}: {str(exc)[:60]})")

    if raw.skipped:
        if fallback:
            result.decisions = rule_decisions
            result.model = "rule-fallback"
            if progress:
                progress(f"[watch hygiene] AI 실패 → rule-fallback ({raw.skipped[:80]})")
        else:
            result.skipped = raw.skipped
            return result
    else:
        result.model = raw.model or "AI"
        try:
            rows = json.loads(raw.bullets[0]) if raw.bullets else []
        except (json.JSONDecodeError, IndexError):
            if fallback:
                result.decisions = rule_decisions
                result.model = "rule-fallback"
            else:
                result.skipped = "응답 형식 오류"
                return result
        else:
            result.decisions = _merge_ai_with_rules(items, rule_decisions, rows, protected, scores)

    if mode == "auto":
        for d in result.prunes[:5]:
            if d.code in protected:
                continue
            if manager.remove(d.code, group):
                result.removed.append(d.label)
    return result


def format_hygiene(result: HygieneResult) -> str:
    from trading.report_format import SEP

    if result.skipped and not result.decisions:
        return "\n".join(
            [
                SEP,
                "[1] 장후 워치리스트 정예화 점검",
                f"* SKIP: {result.skipped}",
                SEP,
            ]
        )
    mode_label = "rule-fallback" if result.is_rule_fallback else "AI 심사"
    if result.model and not result.is_rule_fallback:
        mode_label = f"AI 심사 ({result.model})"
    max_names = result.max_names or 40
    total = result.total_items or len(result.decisions)
    lines = [
        SEP,
        "[1] 장후 워치리스트 정예화 점검",
        f"* 분석 모드: {mode_label} / 전체 {total}종목 (상한 {max_names}종목)",
        f"* 보호 제외: {result.protected_count}종목 (보유·자동청산·갭대기 큐)",
    ]
    prunes = result.prunes
    for d in prunes[:15]:
        detail = d.reason
        if d.score is not None and "점수" not in detail:
            detail = f"점수 {d.score}점 / {d.days}일 경과"
        lines.append(f"- 정리 제안(PRUNE): {d.label} - {detail}")
    if not prunes:
        lines.append("- 정리 제안(PRUNE): 없음")
    if result.removed:
        lines.append(f"> auto 삭제: {', '.join(result.removed)}")
    elif prunes:
        lines.append("> y = PRUNE 전체 삭제 · 번호 = 해당만 · n = 취소 (주문 없음)")
    lines.append("> 요약: 저점수 노이즈 종목 정리로 다음 거래일 워치 스크리닝 순도 개선")
    lines.append(SEP)
    return "\n".join(lines)


def set_prune_pending(group: str, prunes: list[HygieneDecision], timeout_sec: int = 300) -> bool:
    global _pending, _expires, _token, _timer
    if not prunes:
        return False
    with _lock:
        if _timer is not None:
            _timer.cancel()
        _pending = HygienePending(group, list(prunes))
        _expires = time.time() + timeout_sec
        _token += 1
        t = threading.Timer(timeout_sec, _expire, args=(_token,))
        t.daemon = True
        _timer = t
        t.start()
    return True


def _expire(token: int) -> None:
    global _pending
    with _lock:
        if token != _token:
            return
        _pending = None
        if _timer is not None:
            _timer.cancel()


def has_prune_pending() -> bool:
    with _lock:
        return bool(_pending and time.time() < _expires and _pending.prunes)


def pending_prunes() -> HygienePending | None:
    with _lock:
        if not _pending or time.time() >= _expires:
            return None
        return HygienePending(_pending.group, list(_pending.prunes))


def take_prune_pending() -> HygienePending | None:
    global _pending
    with _lock:
        if not _pending or time.time() >= _expires:
            return None
        cur, _pending = _pending, None
        if _timer is not None:
            _timer.cancel()
        return cur


def clear_prune_pending() -> None:
    global _pending
    with _lock:
        _pending = None
        if _timer is not None:
            _timer.cancel()


def apply_prunes(group: str, decisions: list[HygieneDecision]) -> list[str]:
    removed = []
    protected = _protected_codes()
    for d in decisions:
        if normalize_stk_cd(d.code) in protected:
            continue
        if manager.remove(d.code, group):
            removed.append(d.label)
    return removed
