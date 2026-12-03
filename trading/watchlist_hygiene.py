"""관심종목 Gemini 하이진 — 약체 PRUNE 제안 (주문 없음)."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field

from trading.portfolio_advisor import AdvisorResult
from trading.watchlist_manager import DEFAULT_GROUP, WatchItem, manager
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

    @property
    def prunes(self) -> list[HygieneDecision]:
        return [d for d in self.decisions if d.action == "PRUNE"]


@dataclass
class HygienePending:
    group: str
    prunes: list[HygieneDecision] = field(default_factory=list)


def _payload(items: list[WatchItem], *, prune_below: int, max_names: int) -> dict:
    rows = []
    for i in items[:max_names]:
        rows.append({"code": i.code, "name": i.name, "added_at": i.added_at[:10]})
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
            "contents": [{"parts": [{"text": _HYGIENE_PROMPT + "\n[관심종목]\n" + json.dumps(data, ensure_ascii=False)}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
                "responseSchema": _RESPONSE_SCHEMA,
            },
        }
        payload, error = await post_gemini_async(body, log_tag="watch-hygiene", timeout=timeout, rounds=1)
        if error:
            return AdvisorResult(skipped=error if is_quota_error(error) else f"AI 실패 ({error[:60]})")
        text, err = extract_text(payload)
        if err:
            return AdvisorResult(skipped=f"AI 응답 오류 ({err[:60]})")
        try:
            rows = json.loads(text or "[]")
        except json.JSONDecodeError as exc:
            return AdvisorResult(skipped=f"JSON 파싱 실패 ({exc})")
        # reuse bullets field as serialized rows via model only — parse outside
        return AdvisorResult(bullets=[json.dumps(rows, ensure_ascii=False)], model=last_model_used() or "")

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(asyncio.wait_for(_call(), timeout + 5))
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(asyncio.wait_for(_call(), timeout + 5))).result()


def run_hygiene(group: str = DEFAULT_GROUP, *, progress=None) -> HygieneResult:
    from utils.settings import get_watch_settings

    cfg = get_watch_settings()
    mode = str(cfg.get("hygiene", "propose") or "off").lower()
    result = HygieneResult(group=group)
    if mode == "off":
        result.skipped = "설정 off (watchlist.hygiene)"
        return result
    items = manager.items(group)
    if not items:
        result.skipped = "관심종목 없음"
        return result
    if progress:
        progress(f"[watch hygiene] AI 정리 검토 중 ({len(items)}종목 · {mode})")
    data = _payload(items, prune_below=cfg["prune_below_score"], max_names=cfg["hygiene_max_names"])
    raw = _review_sync(data)
    if raw.skipped:
        result.skipped = raw.skipped
        return result
    result.model = raw.model
    try:
        rows = json.loads(raw.bullets[0]) if raw.bullets else []
    except (json.JSONDecodeError, IndexError):
        result.skipped = "응답 형식 오류"
        return result
    by_code = {i.code: i for i in items}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        action = str(row.get("action") or "").strip().upper()
        if code not in by_code or action not in _ACTIONS:
            continue
        result.decisions.append(
            HygieneDecision(code, by_code[code].name, action, str(row.get("reason") or "")[:60])
        )
    if mode == "auto":
        # 점수 힌트 없이 이름만 있을 때: PRUNE 중 최대 5개만 즉시 삭제
        for d in result.prunes[:5]:
            if manager.remove(d.code, group):
                result.removed.append(d.label)
    return result


def format_hygiene(result: HygieneResult) -> str:
    lines = [f"watch hygiene · 그룹 '{result.group}'"]
    if result.skipped:
        lines.append(f"* SKIP: {result.skipped}")
        return "\n".join(lines)
    prunes = result.prunes
    keeps = [d for d in result.decisions if d.action == "KEEP"]
    watches = [d for d in result.decisions if d.action == "WATCH"]
    lines.append(
        f"* 검토 {len(result.decisions)} · KEEP {len(keeps)} · WATCH {len(watches)} · PRUNE {len(prunes)}"
        + (f" · model {result.model}" if result.model else "")
    )
    for d in prunes[:15]:
        lines.append(f"* PRUNE {d.label} — {d.reason}")
    if result.removed:
        lines.append(f"> auto 삭제: {', '.join(result.removed)}")
    elif prunes:
        lines.append("> y = PRUNE 전체 삭제 · 번호 = 해당만 · n = 취소 (주문 없음)")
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
    for d in decisions:
        if manager.remove(d.code, group):
            removed.append(d.label)
    return removed
