"""이벤트 드리븐 분석 — 재료 일정(D-Day) 추적 · 재료 소멸(Sell on News) 판별 · 뉴스 트래픽 폭증.

[일정 추출] 세 출처를 합친다 (같은 유형·날짜면 하나로, 신뢰도 공시 > AI > 정규식)
  1) AI      — ai_news_analyzer 의 Gemini 호출에 schedules 필드를 함께 요청 (추가 API 호출 없음)
  2) 공시    — '잠정실적'·'단일판매ㆍ공급계약체결'·'임상시험' 등 제목이면 결과 발표(RELEASED) 확정
  3) 정규식  — 뉴스 제목·요약의 'YYYY.MM.DD'·'M월 D일'·'오늘/내일/모레' + 이벤트 키워드 + 예정/완료 어휘
[추적] config/data/event_calendar.json 에 종목별 저장 → 뉴스 수집 범위(3일) 밖으로 밀려나도 D-Day 를 계속 센다.
[타임라인] (settings event_driven)
  기대감 형성기 UPCOMING · D-1 ~ D-anticipation_days(7) : 유형 기본점 × 근접 배수(D-3↓ 1.0 · D-7↓ 0.7), 강도 +1~+10
  재료 소멸     예정(UPCOMING·TODAY)으로 추적하던 일정의 D-Day 당일·경과, 또는 그 일정의 결과 발표 후
                released_window_days 일 이내 → 뉴스 점수의 호재분 0점 처리 (악재는 유지)
                · 보유 종목이면 auto sell exit_thirds/3 비중 축소 승인 대기
                  (open_guard_until 이전·hard_floor 미이탈이면 유예 · exit_respect_open_guard).
                · 트래픽 z≥traffic_min_z 폭증 후 수급 < traffic_flow_min 이면 동일 분할 청산 사유.
                사전 예고 없이 나온 결과(일반 수주·실적 기사)는 재료 소멸로 보지 않는다 (기존 AI 뉴스 점수가 판정).
[트래픽 폭증 비율]
  최근 24시간 기사 수 vs 직전 24시간 단위 일별 기사 수 평균·표준편차 (traffic_baseline_days 일)
  기사가 너무 많아 기준 기간을 다 수집하지 못한 종목(대형주)은 폭증 판정을 하지 않는다
  z = (최근 − 평균) ÷ max(표준편차, √평균, 1) · 배수(Traffic Spike Ratio) = 최근 ÷ max(평균, 0.5)
  폭증 = 최근 ≥ traffic_min_recent 건 · 배수 ≥ traffic_min_ratio(3배 = 300%) · z ≥ traffic_min_z
  기사 시각은 news_crawler.TrafficCache(종목별 deque 슬라이딩 윈도 + TTL)에 보관해 짧은 간격 재수집을 막는다.
[재료·일정 점수 — calculate_event_score, 0~100 · 총점 가중치 5%]
  재료 소멸 0 · 폭증+당일 +15%↑ 급등 0(추격 방지) · 폭증+수급 ≥ traffic_flow_min(60) 100 · 폭증만 75
  · D-1~D-7 기대감 50 + 강도×5 · 해당 없음 중립 50
"""

from __future__ import annotations

import json
import math
import re
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from api.news_crawler import NewsBundle, NewsItem

STATUS_UPCOMING = "UPCOMING"
STATUS_TODAY = "TODAY"
STATUS_RELEASED = "RELEASED"
STATUSES = (STATUS_UPCOMING, STATUS_TODAY, STATUS_RELEASED)
_STATUS_RANK = {STATUS_UPCOMING: 0, STATUS_TODAY: 1, STATUS_RELEASED: 2}
_SOURCE_RANK = {"regex": 0, "ai": 1, "disclosure": 2}

# 유형별 기대감 기본점 (D-3 이내 최대치)
EVENT_BASE_PTS = {"PIPELINE": 10, "CONTRACT": 8, "EARNINGS": 6, "MA": 6, "GUIDANCE": 4, "DIVIDEND": 4, "BUYBACK_CANCEL": 4}
DEFAULT_BASE_PTS = 3
EVENT_MAX_PTS = 10
SELL_ON_NEWS_PENALTY = -10
MIN_BASELINE_DAYS = 3
EVENT_NEUTRAL = 50
SPIKE_FULL, SPIKE_PARTIAL = 100, 75
MAX_SCHEDULES = 6
MERGE_RELEASE_DAYS = 3  # RELEASED 가 같은 유형 UPCOMING 과 이 일수 안이면 그 일정의 결과로 본다
_PRUNE_PAST_DAYS = 7
_TITLE_MAX = 40

TYPE_LABELS = {
    "EARNINGS": "실적 발표",
    "GUIDANCE": "실적 전망",
    "PIPELINE": "임상·허가",
    "CONTRACT": "공급계약",
    "MA": "M&A",
    "DIVIDEND": "배당",
    "BUYBACK_CANCEL": "자사주 소각",
    "OTHER": "기타 일정",
}

_CALENDAR_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "event_calendar.json"


def type_label(event_type: str) -> str:
    return TYPE_LABELS.get(event_type, event_type)


# ---------------------------------------------------------------------------
# 일정
# ---------------------------------------------------------------------------


@dataclass
class EventSchedule:
    event_type: str
    title: str
    date: date | None
    status: str
    source: str  # ai / disclosure / regex
    seen: date
    date_text: str = ""
    anticipated: bool = False  # RELEASED 가 미리 추적하던 예정 일정의 결과인지 (재료 소멸 판정 조건)

    @property
    def key(self) -> str:
        return f"{self.event_type}|{self.date.isoformat() if self.date else self.title[:16]}"

    def days_left(self, today: date) -> int | None:
        return (self.date - today).days if self.date else None

    def to_dict(self) -> dict:
        return {
            "event_type": self.event_type,
            "title": self.title,
            "date": self.date.isoformat() if self.date else "",
            "status": self.status,
            "source": self.source,
            "seen": self.seen.isoformat(),
            "date_text": self.date_text,
            "anticipated": self.anticipated,
        }

    @classmethod
    def from_dict(cls, row: dict) -> EventSchedule | None:
        try:
            return cls(
                str(row["event_type"]),
                str(row["title"]),
                date.fromisoformat(row["date"]) if row.get("date") else None,
                str(row["status"]),
                str(row.get("source", "ai")),
                date.fromisoformat(row["seen"]),
                str(row.get("date_text", "")),
                bool(row.get("anticipated", False)),
            )
        except (KeyError, TypeError, ValueError):
            return None


# ---------------------------------------------------------------------------
# 추출 (AI · 공시 규칙 · 정규식)
# ---------------------------------------------------------------------------

_TYPE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("PIPELINE", ("FDA", "PDUFA", "임상", "품목허가", "허가 신청", "탑라인", "톱라인", "ASCO", "ESMO", "AACR", "학회", "기술이전")),
    ("EARNINGS", ("실적 발표", "실적발표", "잠정실적", "잠정 실적", "어닝", "컨퍼런스콜", "실적 공개")),
    ("CONTRACT", ("공급계약", "수주", "입찰", "계약 체결", "본계약")),
    ("MA", ("인수합병", "합병", "M&A", "지분 매각", "인수 계약")),
)
_UPCOMING_WORDS = ("예정", "앞두", "발표할", "공개할", "임박", "다가오", "D-", "대기", "주목")
_RELEASED_WORDS = (
    "발표했", "공개했", "공시했", "발표됐", "공개됐", "획득", "승인받", "승인 받", "통과", "체결했", "수주했", "결과 발표", "실패",
)
# 공시 제목(공백 제거) → 결과 발표 확정
_DISCLOSURE_RELEASED: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("EARNINGS", ("(잠정)실적", "잠정실적")),
    ("CONTRACT", ("단일판매", "공급계약체결")),
    ("PIPELINE", ("임상시험", "품목허가", "기술이전계약")),
    ("MA", ("합병결정", "주식교환", "분할결정")),
)
_YMD = re.compile(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")
_MD = re.compile(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일")
_RELATIVE = (("오늘", 0), ("금일", 0), ("내일", 1), ("익일", 1), ("모레", 2))


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def find_date(text: str, ref: date) -> tuple[date, str] | None:
    """기사 문장에서 날짜 하나 (기사 작성일 ref 기준). 연도 없는 'M월 D일'이 ref 보다 180일↑ 과거면 다음 해."""
    m = _YMD.search(text)
    if m:
        found = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if found:
            return found, m.group(0)
    m = _MD.search(text)
    if m:
        found = _safe_date(ref.year, int(m.group(1)), int(m.group(2)))
        if found and found < ref - timedelta(days=180):
            found = _safe_date(ref.year + 1, found.month, found.day)
        if found:
            return found, m.group(0)
    for word, offset in _RELATIVE:
        if word in text:
            return ref + timedelta(days=offset), word
    return None


def _match_type(text: str) -> str:
    upper = text.upper()
    for event_type, words in _TYPE_KEYWORDS:
        if any(w.upper() in upper for w in words):
            return event_type
    return ""


class ScheduleExtractor:
    """뉴스·공시·AI 응답 → EventSchedule 목록 (순수 함수 묶음)."""

    @staticmethod
    def from_ai(rows: Any, today: date) -> list[EventSchedule]:
        out: list[EventSchedule] = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            status = str(row.get("status", "")).strip().upper()
            title = str(row.get("title", "")).strip()[:_TITLE_MAX]
            raw_date = str(row.get("date", "")).strip()
            try:
                when = date.fromisoformat(raw_date) if raw_date else None
            except ValueError:
                when = None
            if status not in STATUSES or not title or when is None:
                continue  # D-Day 를 셀 수 없는 일정은 점수에 쓰지 않는다
            event_type = str(row.get("event_type", "OTHER")).strip().upper() or "OTHER"
            out.append(EventSchedule(event_type, title, when, status, "ai", today, str(row.get("date_text", ""))[:30]))
        return out[:MAX_SCHEDULES]

    @staticmethod
    def from_disclosures(items: list[NewsItem], today: date) -> list[EventSchedule]:
        out: list[EventSchedule] = []
        for item in items:
            title = item.title.replace(" ", "")
            for event_type, words in _DISCLOSURE_RELEASED:
                if any(w in title for w in words):
                    out.append(
                        EventSchedule(event_type, item.title[:_TITLE_MAX], item.at.date(), STATUS_RELEASED, "disclosure", today)
                    )
                    break
        return out

    @staticmethod
    def from_news(items: list[NewsItem], today: date) -> list[EventSchedule]:
        out: list[EventSchedule] = []
        for item in items:
            text = f"{item.title} {item.body}"
            event_type = _match_type(text)
            if not event_type:
                continue
            ref = item.at.date()
            found = find_date(text, ref)
            released = any(w in text for w in _RELEASED_WORDS)
            upcoming = any(w in text for w in _UPCOMING_WORDS)
            if released and not upcoming:
                when, date_text, status = (found[0] if found and found[0] <= ref else ref), (found[1] if found else ""), STATUS_RELEASED
            elif found and found[0] >= ref and upcoming:  # '예정·앞두고' 어휘 없는 날짜·'오늘'은 잡음이 많아 제외
                when, date_text = found
                status = STATUS_TODAY if when == today else STATUS_UPCOMING
            else:
                continue
            out.append(EventSchedule(event_type, item.title[:_TITLE_MAX], when, status, "regex", today, date_text))
        return out[:MAX_SCHEDULES]


# ---------------------------------------------------------------------------
# 추적 캘린더
# ---------------------------------------------------------------------------


def _better(new: EventSchedule, old: EventSchedule) -> bool:
    if _STATUS_RANK[new.status] != _STATUS_RANK[old.status]:
        return _STATUS_RANK[new.status] > _STATUS_RANK[old.status]
    return _SOURCE_RANK.get(new.source, 0) >= _SOURCE_RANK.get(old.source, 0)


def merge_schedules(existing: list[EventSchedule], incoming: list[EventSchedule], today: date) -> list[EventSchedule]:
    """같은 key 는 상태가 더 진행됐거나 출처 신뢰도가 같거나 높은 쪽으로 교체.
    RELEASED 가 같은 유형 UPCOMING·TODAY 와 MERGE_RELEASE_DAYS 일 안이면 그 예정 일정의 결과(anticipated)로 표시하고
    예정 항목을 지운다. 사전 예고 없이 나온 결과(일반 호재·악재)는 anticipated=False 로 남아 재료 소멸 판정에 쓰지 않는다.
    D+_PRUNE_PAST_DAYS 지난 일정은 정리."""
    entries = {s.key: s for s in existing}
    for s in incoming:
        old = entries.get(s.key)
        if old is None or _better(s, old):
            if old is not None:
                s.anticipated = s.anticipated or old.anticipated
            entries[s.key] = s
    released = [s for s in entries.values() if s.status == STATUS_RELEASED and s.date]
    for key, s in list(entries.items()):
        if s.status == STATUS_RELEASED or s.date is None:
            continue
        match = [r for r in released if r.event_type == s.event_type and abs((r.date - s.date).days) <= MERGE_RELEASE_DAYS]
        if match:
            for r in match:
                r.anticipated = True
            del entries[key]
    keep = [s for s in entries.values() if s.date is None or (today - s.date).days <= _PRUNE_PAST_DAYS]
    return sorted(keep, key=lambda s: (s.date or date.max, s.event_type))


class EventCalendar:
    """종목별 일정 영속 저장 (스레드 안전 · 원자적 쓰기)."""

    def __init__(self, path: Path = _CALENDAR_FILE) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, list[dict]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def get(self, code: str) -> list[EventSchedule]:
        with self._lock:
            rows = self._load().get(code, [])
        return [s for s in (EventSchedule.from_dict(r) for r in rows) if s is not None]

    def merge(self, code: str, incoming: list[EventSchedule], today: date) -> list[EventSchedule]:
        with self._lock:
            data = self._load()
            existing = [s for s in (EventSchedule.from_dict(r) for r in data.get(code, [])) if s is not None]
            merged = merge_schedules(existing, incoming, today)
            if merged:
                data[code] = [s.to_dict() for s in merged]
            else:
                data.pop(code, None)
            self._save(data)
        return merged


# ---------------------------------------------------------------------------
# 점수
# ---------------------------------------------------------------------------


@dataclass
class EventTimelineScore:
    score: int = 0  # −10 (재료 소멸) ~ +10 (기대감)
    exhausted: bool = False  # 재료 소멸 (Sell on News)
    reason: str = ""
    focus: EventSchedule | None = None
    days_left: int | None = None
    exhausted_source: str = ""  # regex / ai / disclosure
    exhausted_type: str = ""  # OTHER / EARNINGS / ...
    exhausted_base_pts: int = 0
    has_major_upcoming: bool = False
    upcoming_pts: int = 0
    suppressed_exhausted_note: str = ""

    @property
    def label(self) -> str:
        if self.exhausted:
            return f"재료 소멸 ({self.reason})"
        if self.score:
            return f"{self.reason} (강도 {self.score}/{EVENT_MAX_PTS})"
        return ""


@dataclass
class NewsTrafficScore:
    recent: int = 0  # 최근 24시간 기사 수
    mean: float = 0.0  # 기준선 일평균
    std: float = 0.0
    days: int = 0  # 기준선 일수
    z: float = 0.0
    ratio: float = 0.0
    day_pct: float | None = None
    spike: bool = False
    note: str = ""

    @property
    def label(self) -> str:
        if self.days < MIN_BASELINE_DAYS:
            return f"트래픽 {self.note}" if self.note else ""
        head = f"트래픽 {self.recent}건/24h · 평소 {self.mean:.1f}건 ({self.ratio:.1f}배, z {self.z:+.1f})"
        return f"{head} 폭증" if self.spike else head


class EventDrivenAnalyzer:
    """이벤트 타임라인 + 뉴스 트래픽 점수. evaluate() 가 NewsScore 에 결과를 채운다 (예외를 던지지 않음)."""

    def __init__(self, cfg: dict | None = None, calendar: EventCalendar | None = None) -> None:
        if cfg is None:
            from utils.settings import get_event_driven

            cfg = get_event_driven()
        self.cfg = cfg
        self.calendar = calendar or EventCalendar()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    # -- 타임라인 ---------------------------------------------------------

    def timeline(self, schedules: list[EventSchedule], today: date) -> EventTimelineScore:
        window = int(self.cfg["released_window_days"])
        horizon = int(self.cfg["anticipation_days"])
        exhausted: list[tuple[EventSchedule, str]] = []
        upcoming: list[tuple[int, EventSchedule, int]] = []
        for s in schedules:
            d = s.days_left(today)
            if d is None:
                continue
            label = f"{type_label(s.event_type)} {s.date:%m/%d}"
            if s.status == STATUS_RELEASED:
                if s.anticipated and 0 <= -d <= window:
                    exhausted.append((s, f"{label} 결과 발표"))
            elif d <= 0:
                if -d <= window:
                    exhausted.append((s, f"{label} D-Day" if d == 0 else f"{label} D-Day 경과(D+{-d})"))
            elif d <= horizon:
                factor = 1.0 if d <= 3 else 0.7 if d <= 7 else 0.4
                pts = round(EVENT_BASE_PTS.get(s.event_type, DEFAULT_BASE_PTS) * factor)
                upcoming.append((pts, s, d))
        major_min = int(self.cfg.get("major_upcoming_min_pts", 6))
        major_upcoming = [
            (pts, s, d)
            for pts, s, d in upcoming
            if EVENT_BASE_PTS.get(s.event_type, DEFAULT_BASE_PTS) >= major_min
        ]
        if exhausted:
            s, reason = max(
                exhausted,
                key=lambda t: (
                    _SOURCE_RANK.get(t[0].source, 0),
                    EVENT_BASE_PTS.get(t[0].event_type, DEFAULT_BASE_PTS),
                ),
            )
            upcoming_pts = max((EVENT_BASE_PTS.get(u.event_type, DEFAULT_BASE_PTS) for _, u, _ in upcoming), default=0)
            return EventTimelineScore(
                SELL_ON_NEWS_PENALTY,
                True,
                reason,
                s,
                s.days_left(today),
                exhausted_source=str(s.source or ""),
                exhausted_type=str(s.event_type or ""),
                exhausted_base_pts=int(EVENT_BASE_PTS.get(s.event_type, DEFAULT_BASE_PTS)),
                has_major_upcoming=bool(major_upcoming),
                upcoming_pts=int(upcoming_pts),
            )
        if upcoming:
            pts, s, d = max(upcoming, key=lambda t: t[0])
            return EventTimelineScore(min(EVENT_MAX_PTS, pts), False, f"{type_label(s.event_type)} D-{d} 기대감", s, d)
        return EventTimelineScore()

    # -- 트래픽 -----------------------------------------------------------

    def traffic(
        self, timestamps: list[datetime], now: datetime, day_pct: float | None, *, complete: bool = True
    ) -> NewsTrafficScore:
        """complete=False(수집 상한에 걸린 대형주)면 폭증 판정을 하지 않는다 — 네이버 페이지가 시간순이 아니라
        부분 수집분으로는 최근·과거 기사 비율이 왜곡된다 (최근만 많이 잡히면 가짜 폭증).
        추격 방지(당일 급등)는 calculate_event_score 에서 판정."""
        cfg = self.cfg
        out = NewsTrafficScore(day_pct=day_pct)
        cut = now - timedelta(hours=24)
        out.recent = sum(1 for t in timestamps if t > cut)
        if not complete:
            out.note = f"기준선 부족 (기사 과다로 {int(cfg['traffic_baseline_days'])}일치 수집 불가)"
            return out
        start = now - timedelta(days=int(cfg["traffic_baseline_days"]))
        out.days = max(0, int((cut - start).total_seconds() // 86400))
        if out.days < MIN_BASELINE_DAYS:
            out.note = f"기준선 부족 ({out.days}일 < {MIN_BASELINE_DAYS}일)"
            return out
        counts = [0] * out.days
        for t in timestamps:
            if t > cut:
                continue
            k = int((cut - t).total_seconds() // 86400)
            if k < out.days:
                counts[k] += 1
        out.mean = sum(counts) / out.days
        out.std = math.sqrt(sum((c - out.mean) ** 2 for c in counts) / out.days)
        out.z = (out.recent - out.mean) / max(out.std, math.sqrt(out.mean), 1.0)
        out.ratio = out.recent / max(out.mean, 0.5)
        out.spike = (
            out.recent >= int(cfg["traffic_min_recent"])
            and out.ratio >= float(cfg["traffic_min_ratio"])
            and out.z >= float(cfg["traffic_min_z"])
        )
        return out

    # -- 통합 -------------------------------------------------------------

    def extract(self, bundle: NewsBundle | None, ai_rows: Any, today: date) -> list[EventSchedule]:
        found = ScheduleExtractor.from_ai(ai_rows, today)
        if bundle is not None:
            found += ScheduleExtractor.from_disclosures(bundle.disclosures, today)
            found += ScheduleExtractor.from_news(bundle.news, today)
        return found

    def evaluate(
        self,
        score: Any,
        bundle: NewsBundle | None,
        traffic_data: tuple[list[datetime], bool] | None,
        *,
        now: datetime | None = None,
    ) -> None:
        """score(NewsScore) 의 schedules · timeline · traffic 을 채운다.
        traffic_data: news_crawler.fetch_traffic_timelines 의 (기사 시각, 기준 기간 전체 수집 여부) 또는 None(실패)."""
        if not self.enabled:
            return
        now = now or datetime.now()
        today = now.date()
        try:
            found = self.extract(bundle, getattr(score, "ai_schedules", None), today)
            score.schedules = self.calendar.merge(score.code, found, today)
            score.timeline = self.timeline(score.schedules, today)
        except Exception as exc:
            print(f"[event] {score.code} 일정 분석 실패: {exc}", flush=True)
        try:
            day_pct = bundle.profile.day_pct if bundle is not None and bundle.profile is not None else None
            if traffic_data is None:
                score.traffic = NewsTrafficScore(day_pct=day_pct, note="기사 시각 수집 실패")
            else:
                timestamps, complete = traffic_data
                score.traffic = self.traffic(timestamps, now, day_pct, complete=complete)
        except Exception as exc:
            print(f"[event] {score.code} 트래픽 분석 실패: {exc}", flush=True)


@dataclass
class EventCatalystScore:
    score: int = EVENT_NEUTRAL  # 0~100 (총점 '재료' 카테고리)
    verdict: str = "재료·일정 신호 없음 (중립)"
    lines: list[str] = field(default_factory=list)  # 리포트용 근거 줄 (마지막 줄 = 점수 산출)


_cfg_cache: tuple[float, dict] | None = None
_CFG_TTL_SEC = 60.0


def _event_cfg() -> dict:
    """총점은 리포트 한 번에도 여러 번 다시 계산되므로 설정을 60초 캐시."""
    global _cfg_cache
    import time

    from utils.settings import get_event_driven

    now = time.monotonic()
    if _cfg_cache is None or now - _cfg_cache[0] > _CFG_TTL_SEC:
        _cfg_cache = (now, get_event_driven())
    return _cfg_cache[1]


def _cfg_int(cfg: dict, key: str, default: int) -> int:
    try:
        return int(cfg.get(key, default))
    except (TypeError, ValueError):
        return default


def _cfg_float(cfg: dict, key: str, default: float) -> float:
    try:
        return float(cfg.get(key, default))
    except (TypeError, ValueError):
        return default


def _timeline_meta(timeline: Any) -> tuple[str, str, int]:
    source = str(getattr(timeline, "exhausted_source", "") or "")
    event_type = str(getattr(timeline, "exhausted_type", "") or "")
    try:
        base = int(getattr(timeline, "exhausted_base_pts", 0) or 0)
    except (TypeError, ValueError):
        base = 0
    focus = getattr(timeline, "focus", None)
    if focus is not None:
        source = source or str(getattr(focus, "source", "") or "")
        event_type = event_type or str(getattr(focus, "event_type", "") or "")
        if base <= 0:
            base = int(EVENT_BASE_PTS.get(event_type, DEFAULT_BASE_PTS))
    return source, event_type, base


def _is_minor_regex(timeline: Any, cfg: dict) -> bool:
    source, event_type, base = _timeline_meta(timeline)
    min_base = _cfg_int(cfg, "sell_on_news_min_base_pts", 4)
    return source == "regex" and (event_type == "OTHER" or base < min_base)


def _day_change(explicit: float | None, traffic: Any) -> float | None:
    if explicit is not None:
        try:
            return float(explicit)
        except (TypeError, ValueError):
            return None
    raw = getattr(traffic, "day_pct", None) if traffic is not None else None
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def calculate_event_score(
    timeline: EventTimelineScore | None,
    traffic: NewsTrafficScore | None,
    *,
    supply_100: int | None = None,
    day_change_pct: float | None = None,
    cfg: dict | None = None,
) -> EventCatalystScore:
    """재료·일정 모멘텀 0~100 (총점 5% 카테고리). 판정 순서:
      1) 재료 소멸(Sell on News) → 0
      2) 트래픽 폭증인데 당일 ≥ traffic_surge_cap_pct(+15%) → 0 (고점 추격 방지)
      3) 트래픽 폭증(평소 3배↑): 수급 ≥ traffic_flow_min(60) → 100 (FOMO 직전 초기 신호) · 수급 미동반 → 75
         당일 ≥ traffic_half_pct(+5%) 이거나 등락률 미확인이면 최대 75
      4) D-1 ~ D-anticipation_days 기대감 → 50 + 타임라인 강도(1~10)×5
      3·4 가 함께면 큰 쪽, 해당 없으면 중립 50."""
    cfg = cfg or _event_cfg()
    lines = [f"일정: {timeline.label}" if timeline is not None and timeline.label else "일정: 추적 중인 D-Day 없음"]
    lines.append(traffic.label if traffic is not None and traffic.label else "트래픽: 미수집")

    def done(score: int, verdict: str) -> EventCatalystScore:
        return EventCatalystScore(score, verdict, lines + [f"점수 산출: {verdict} -> {score}점"])

    flow_min = _cfg_int(cfg, "traffic_flow_min", 60)
    day_pct = _day_change(day_change_pct, traffic)
    if timeline is not None and timeline.exhausted:
        if getattr(timeline, "has_major_upcoming", False):
            try:
                upcoming_pts = int(getattr(timeline, "upcoming_pts", 0) or 0)
            except (TypeError, ValueError):
                upcoming_pts = 0
            score = max(20, min(50, 25 + upcoming_pts * 2))
            return done(score, f"재료 소멸과 주요 예정 일정 공존 — {timeline.reason}")
        supply_ok = supply_100 is None or int(supply_100) >= flow_min
        if _is_minor_regex(timeline, cfg) and supply_ok:
            minor = _cfg_int(cfg, "minor_exhausted_score", 40)
            return done(minor, f"사소한 일정 소멸 — 강제 0점 대신 중립 유지 ({timeline.reason})")
        return done(0, f"재료 소멸 (Sell on News) — {timeline.reason}")
    candidates: list[tuple[int, str]] = []
    if traffic is not None and traffic.spike:
        cap, half = float(cfg["traffic_surge_cap_pct"]), float(cfg["traffic_half_pct"])
        adverse_drop = _cfg_float(cfg, "traffic_adverse_drop_pct", -3.0)
        if day_pct is not None and day_pct <= adverse_drop:
            adverse = _cfg_int(cfg, "traffic_adverse_score", 20)
            return done(adverse, f"트래픽 폭증(하락 동반·악재 주의) · 당일 {day_pct:+.1f}%")
        if day_pct is not None and day_pct >= cap:
            return done(0, f"트래픽 {traffic.ratio:.1f}배 폭증이나 당일 {day_pct:+.1f}% ≥ +{cap:g}% 급등 — 추격 방지")
        flow = f"수급 {supply_100}점" if supply_100 is not None else "수급 미확인"
        if supply_100 is not None and supply_100 >= flow_min:
            pts, why = SPIKE_FULL, f"트래픽 {traffic.ratio:.1f}배 폭증 + {flow} ≥ {flow_min} (FOMO 직전 초기 신호)"
        else:
            pts, why = SPIKE_PARTIAL, f"트래픽 {traffic.ratio:.1f}배 폭증 · {flow} < {flow_min} (수급 미동반)"
        if pts > SPIKE_PARTIAL and (day_pct is None or day_pct >= half):
            pts = SPIKE_PARTIAL
            why += f" · 당일 {day_pct:+.1f}% ≥ +{half:g}%" if day_pct is not None else " · 등락률 미확인"
        candidates.append((pts, why))
    if timeline is not None and timeline.score > 0:
        candidates.append((min(100, EVENT_NEUTRAL + timeline.score * 5), f"{timeline.reason} (기대감 형성기)"))
    if candidates:
        return done(*max(candidates, key=lambda c: c[0]))
    return done(EVENT_NEUTRAL, "기대감·폭증 신호 없음 (중립)")


def sell_on_news_reason(
    news: Any,
    *,
    supply_100: int | None = None,
    day_change_pct: float | None = None,
    cfg: dict | None = None,
) -> str:
    """보유 종목 방어 매도 사유 (재료 소멸·트래픽 피크 후 수급 약화). 설정 off/해당 없으면 빈 문자열.

    1) 추적 일정 재료 소멸(exhausted · released_window 내)
    2) 트래픽 z≥traffic_min_z 폭증인데 수급 < traffic_flow_min → 피크 후 수급 약화
    """
    if cfg is None:
        from utils.settings import get_event_driven

        cfg = get_event_driven()
    if not cfg.get("enabled", True) or not cfg.get("exit_on_sell_news", True):
        return ""
    timeline = getattr(news, "timeline", None)
    traffic = getattr(news, "traffic", None)
    flow_min = _cfg_int(cfg, "traffic_flow_min", 60)
    supply = None
    if supply_100 is not None:
        try:
            supply = int(supply_100)
        except (TypeError, ValueError):
            supply = None
    if timeline is not None and getattr(timeline, "exhausted", False):
        minor = bool(cfg.get("sell_on_news_ignore_minor_regex", True)) and _is_minor_regex(timeline, cfg)
        weak = supply is not None and supply < flow_min
        source, _, _ = _timeline_meta(timeline)
        strong_min = _cfg_int(cfg, "sell_on_news_strong_supply_min", 75)
        if minor and not weak:
            timeline.suppressed_exhausted_note = "사소한 regex 일정 · 수급 약화 없음"
            return ""
        if supply is not None and supply >= strong_min and source != "disclosure":
            timeline.suppressed_exhausted_note = "strong_supply_hold"
            return ""
        return str(getattr(timeline, "reason", "") or "재료 소멸")
    if traffic is not None and getattr(traffic, "spike", False):
        day = _day_change(day_change_pct, traffic)
        if supply is not None and supply < flow_min:
            peak_gain = _cfg_float(cfg, "traffic_peak_min_gain_pct", 3.0)
            if day is None or day >= peak_gain:
                z = getattr(traffic, "z", None)
                ratio = getattr(traffic, "ratio", None)
                z_txt = f"z={float(z):.1f}" if z is not None else "폭증"
                r_txt = f"{float(ratio):.1f}배" if ratio is not None else ""
                return f"트래픽 피크({z_txt}{('·' + r_txt) if r_txt else ''}) 후 수급 약화({supply}<{flow_min})"
        adverse_drop = _cfg_float(cfg, "traffic_adverse_drop_pct", -3.0)
        if day is not None and day <= adverse_drop:
            return "하락 동반 뉴스 폭증(악재 주의)"
    return ""
