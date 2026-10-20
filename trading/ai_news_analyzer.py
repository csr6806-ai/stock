"""AI 뉴스·공시 호재/악재 정량 평가 (명령의 news 옵션).

종목별 최근 3일 뉴스(제목·요약)·거래소 공시 제목·종목 개요(시총·PER·최근 등락·증권사 리포트, api/news_crawler)를
BATCH_SIZE 종목씩 묶어 Gemini 에 보낸다. AI 는 사건(event)마다 아래를 판정만 하고, 점수는 코드가 계산한다.
  event_type  : EVENT_TYPES 중 하나 → 허용 impact 범위로 클램프 (예: 성과급·인건비 −4~+1 이라 큰 호재가 될 수 없음)
  impact      : 규모 최대·확정·신규일 때의 강도 (부호 포함)
  relevance   : 직접 1.0 / 간접(업황·경쟁사) 0.4
  certainty   : 확정(공시) 1.0 / 보도 0.7 / 전망·추정 0.4
  novelty     : 신규 1.0 / 후속·재탕 0.5 / 주가 선반영 0.25
  materiality : 시총·이익 대비 규모 대 1.0 / 중 0.6 / 소 0.3
  사건 점수 = impact × 가중치 곱 (반올림, 0 이면 '중립' — 리포트에 근거만 표시)
  호재 합계 0~+30 · 악재 합계 0~-30 · news_score = 호재 + 악재 (-30~+30)
  sentiment: +5↑ POSITIVE / -5↓ NEGATIVE / 그 외 NEUTRAL
치명적 악재(is_critical_risk): 횡령·배임, 거래정지 사유, 대규모 주주배정 유상증자 등 — AI 판정 또는
  공시 제목 키워드(CRITICAL_KEYWORDS, AI 호출이 실패해도 적용).
명령별 반영: analyze·recmtotal·auto buy 는 총점에 가감 + 치명적 악재면 0점 차단,
  auto sell 은 음수 점수의 절댓값을 위험 트랙에 가산, anal(보유 종목) 은 보유 판단 점수에 가감.
결과는 종목별 CACHE_SEC(1시간) 메모리 캐시 — 실패·부분 실패 결과는 캐시하지 않는다.
Fallback: 뉴스 없음·AI 오류·시간 초과 → news_score 0 (error 에 사유, 명령 전체는 계속 진행).

이벤트 드리븐 확장 (trading/event_driven_analyzer.py):
  같은 Gemini 호출에 schedules(재료 일정 D-Day·상태)를 함께 받아 공시·정규식 추출과 합친 뒤 캘린더로 추적.
  timeline : D-1~D-7 기대감 강도 · 재료 소멸(Sell on News)이면 news_score 의 호재분을 0점 처리
  traffic  : 최근 24시간 기사 수 폭증 비율(z·배수)
  두 결과는 총점의 '재료' 카테고리(5%) 점수로 환산된다 (event_driven_analyzer.calculate_event_score).
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime

from api.news_crawler import NEWS_DAYS, NewsBundle, fetch_news_bundles, fetch_traffic_timelines
from trading.event_driven_analyzer import (
    MAX_SCHEDULES,
    STATUSES,
    EventCatalystScore,
    EventDrivenAnalyzer,
    EventSchedule,
    EventTimelineScore,
    NewsTrafficScore,
    calculate_event_score,
)
from utils.gemini import GEMINI_MODEL_CANDIDATES, extract_text, last_model_used, post_gemini_async
from utils.tg_format import bold, esc, italic

# 일반 flash 모델 우선(심층 판정), 과부하 시 lite 로 fallback. flash-latest 별칭은 응답 지연이 잦아 마지막
NEWS_MODELS = tuple(sorted(GEMINI_MODEL_CANDIDATES, key=lambda m: m == "gemini-flash-latest"))

MAX_PTS = 30
ITEM_MAX_PTS = 15
SENTIMENT_PTS = 5
CACHE_SEC = 3600
BATCH_SIZE = 4
LLM_CONCURRENCY = 3
REQUEST_TIMEOUT_SEC = 45.0
BATCH_TIMEOUT_SEC = 120
TOTAL_TIMEOUT_SEC = 240
MAX_EVENTS = 8
MAX_NEUTRAL = 3
_TEXT_MAX = 60
_WHY_MAX = 60
_ERROR_MAX = 120

# 공시 제목에 있으면 AI 판정과 무관하게 치명적 악재 (해제·재개·예고 공시는 제외)
CRITICAL_KEYWORDS = (
    "횡령", "배임", "매매거래정지", "거래정지", "상장폐지", "상장적격성", "의견거절", "감사의견거절", "회생절차", "부도",
)
_RELEASE_WORDS = ("해제", "재개", "예고")


@dataclass(frozen=True)
class EventType:
    label: str
    lo: int  # 허용 impact 하한 (악재 최대)
    hi: int  # 허용 impact 상한 (호재 최대)
    guide: str


EVENT_TYPES: dict[str, EventType] = {
    "BUYBACK_CANCEL": EventType("자사주 소각", 0, 12, "소각 결정·소각 목적 매입 (유통 주식 감소)"),
    "BUYBACK": EventType("자사주 취득·신탁", 0, 8, "소각 계획 없는 취득·신탁 계약"),
    "DIVIDEND": EventType("배당 정책", -6, 8, "배당 확대·특별배당 + / 축소·중단 −"),
    "EARNINGS": EventType("실적 발표", -12, 12, "잠정·확정 실적이 컨센서스 대비 서프라이즈 + / 쇼크 − / 부합 0"),
    "GUIDANCE": EventType("실적 전망", -6, 6, "회사 가이던스·증권가 추정치 상향 + / 하향 −"),
    "CONTRACT": EventType("수주·공급계약", -10, 12, "구속력 있는 계약(금액·매출 대비 비율) + / 해지·취소 −"),
    "PIPELINE": EventType("임상·허가·기술이전", -15, 15, "임상 성공·허가·기술수출 + / 실패·불발·권리 반환 −"),
    "MA": EventType("M&A·지분 거래", -8, 10, "시너지·저가 인수·고가 매각 + / 고가 인수·핵심 자산 매각 −"),
    "EQUITY_RAISE": EventType("공모·주주배정 유상증자", -15, 0, "주식 수 희석"),
    "EQUITY_PRIVATE": EventType("제3자배정 증자·투자 유치", -5, 6, "전략적 투자자·할증 + / 할인 발행 희석 −"),
    "MEZZANINE": EventType("CB·BW·EB 발행", -8, 0, "잠재 희석·오버행"),
    "GOVERNANCE": EventType("지배구조·경영권", -15, 5, "횡령·배임·경영권 분쟁 − / 지배구조 개선·주주 친화 정책 +"),
    "LEGAL": EventType("소송·규제·제재", -10, 4, "패소·제재·리콜 − / 승소·규제 해소 +"),
    "INSIDER": EventType("대주주·내부자 지분", -8, 5, "대량 매도·블록딜·보호예수 해제 − / 장내 매수 +"),
    "ANALYST": EventType("증권사 의견", -3, 3, "목표가·투자의견 상향 + / 하향 −"),
    "LABOR_COST": EventType(
        "성과급·인건비·노사", -4, 1, "성과급·임금 인상·파업 = 비용 증가·생산 차질 (실적 호조의 '결과'일 뿐 호재 아님)"
    ),
    "CAPEX": EventType("투자·증설", -3, 5, "수요가 확인된 증설 + / 과잉 투자·재무 부담 −"),
    "PARTNERSHIP": EventType("협력·MOU·행사", -1, 3, "금액·구속력 없는 협력·MOU·방문·행사·수상·ESG"),
    "INDUSTRY": EventType("업황·정책·경쟁사", -4, 4, "회사 고유 사건이 아닌 산업·거시·정책·경쟁사 뉴스"),
    "OTHER": EventType("기타", -2, 2, "위 유형에 없는 사건"),
}
_OTHER = "OTHER"

# 판정 → (가중치, 표시). 모르는 값이면 마지막 인자(가장 보수적인 값)로 본다
RELEVANCE = {"DIRECT": (1.0, "직접"), "INDIRECT": (0.4, "간접")}
CERTAINTY = {"CONFIRMED": (1.0, "확정"), "REPORTED": (0.7, "보도"), "SPECULATIVE": (0.4, "전망")}
NOVELTY = {"NEW": (1.0, "신규"), "FOLLOW_UP": (0.5, "후속"), "PRICED_IN": (0.25, "선반영")}
MATERIALITY = {"HIGH": (1.0, "규모 대"), "MEDIUM": (0.6, "규모 중"), "LOW": (0.3, "규모 소")}
_FACTORS = (
    ("relevance", RELEVANCE, "INDIRECT"),
    ("certainty", CERTAINTY, "SPECULATIVE"),
    ("novelty", NOVELTY, "FOLLOW_UP"),
    ("materiality", MATERIALITY, "LOW"),
)


def _enum(values) -> dict:
    return {"type": "STRING", "enum": list(values)}


_EVENT_FIELDS = ("summary", "event_type", "rationale", "relevance", "certainty", "novelty", "materiality", "impact")
_EVENT_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "event_type": _enum(EVENT_TYPES),
        "rationale": {"type": "STRING"},
        "relevance": _enum(RELEVANCE),
        "certainty": _enum(CERTAINTY),
        "novelty": _enum(NOVELTY),
        "materiality": _enum(MATERIALITY),
        "impact": {"type": "INTEGER"},
    },
    "required": list(_EVENT_FIELDS),
    "propertyOrdering": list(_EVENT_FIELDS),  # 근거·판정을 먼저 쓰고 impact 를 마지막에
}
_SCHEDULE_FIELDS = ("title", "event_type", "date_text", "date", "status")
_SCHEDULE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "event_type": _enum(EVENT_TYPES),
        "date_text": {"type": "STRING"},
        "date": {"type": "STRING"},
        "status": _enum(STATUSES),
    },
    "required": list(_SCHEDULE_FIELDS),
    "propertyOrdering": list(_SCHEDULE_FIELDS),  # 원문 날짜 표현을 먼저 적고 환산 날짜를 쓰게
}
_STOCK_FIELDS = ("code", "events", "schedules", "is_critical_risk", "critical_reason")
_RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "events": {"type": "ARRAY", "items": _EVENT_SCHEMA},
            "schedules": {"type": "ARRAY", "items": _SCHEDULE_SCHEMA},
            "is_critical_risk": {"type": "BOOLEAN"},
            "critical_reason": {"type": "STRING"},
        },
        "required": list(_STOCK_FIELDS),
        "propertyOrdering": list(_STOCK_FIELDS),
    },
}

_TYPE_TABLE = "\n".join(
    f"- {key} ({t.label}) {t.lo:+d}~{t.hi:+d}: {t.guide}" for key, t in EVENT_TYPES.items()
)

_PROMPT_HEAD = f"""당신은 한국 주식 바이사이드 이벤트 드리븐 애널리스트입니다. 종목별 최근 {NEWS_DAYS}일 뉴스·공시와 종목 개요를 읽고
'주당 가치·주가(향후 1~20거래일)'를 실제로 바꾸는 사건만 events 로 구조화하세요.
최종 점수는 코드가 event_type 허용 범위와 판정 가중치(relevance·certainty·novelty·materiality)로 다시 계산합니다.
기사 분위기가 아니라 주주 입장의 손익을 냉정하게 판정하는 것이 핵심입니다.

[사건마다 판단 순서]
1. 묶기: 같은 사건을 다룬 여러 기사·공시는 event 하나로.
2. rationale(주가 영향 경로, 40자 이내): 이익(매출·마진)·현금흐름 / 주주환원(소각·배당) / 주식 수 희석 / 재무·법적 위험 /
   수급(오버행·블록딜) / 밸류에이션 재평가 중 어느 경로로 주당 가치가 바뀌는지. 경로를 댈 수 없으면 impact 0.
3. 방향 착시 주의:
   - 실적이 좋아서 생긴 '결과'(성과급·보너스·임금 인상·채용 확대 등)는 호재가 아닙니다. 실적 자체는 이미 공개·반영된 정보이고,
     사건 자체는 인건비 증가이므로 LABOR_COST 로 0 또는 음수. '잭팟·역대급 성과급' 기사도 같습니다.
   - 회사가 돈을 쓰는 사건(시설투자·인수·기부·출연)은 기대수익이 비용을 넘는다는 구체적 근거가 있을 때만 양수.
   - '잭팟·대박·쇼크·폭락' 같은 어조, 주가 등락·시황 해설 기사, 단순 순위·관심 기사는 사건이 아니므로 제외.
   - 금액·구속력이 없는 협력·MOU·방문·행사·수상·ESG 는 PARTNERSHIP 범위 안에서 낮게.
   - 증권사 리포트·전망 기사는 새 숫자(실적 추정치·목표가 변경)가 있을 때만 GUIDANCE·ANALYST 로.
4. relevance: 이 회사 자체 사건 DIRECT / 업황·정책·경쟁사·거래처 뉴스 INDIRECT.
5. certainty: 공시·회사 공식 발표·확정 사실 CONFIRMED / 언론 보도·관계자 발언 REPORTED / 전망·추정·루머·예상 SPECULATIVE.
6. novelty: 최근 {NEWS_DAYS}일 처음 나온 정보 NEW / 이미 알려진 사건의 후속·재탕 FOLLOW_UP /
   '최근 주가'에 이미 크게 반영(사건 방향으로 급등락)된 경우 PRICED_IN.
7. materiality: 시가총액·연간 이익 대비 규모. 대략 시총 1%↑ 또는 연 이익 5%↑ 영향이면 HIGH, 그 1/5 수준 MEDIUM,
   그 이하·규모 불명 LOW. 같은 금액이라도 대형주일수록 낮게 판단.
8. impact: event_type 허용 범위 안의 정수(호재 +, 악재 −). '직접·확정·신규·규모 대'일 때의 강도로 매기세요
   — 4~7번 가중치는 코드가 곱합니다. 판단 근거를 남기기 위해 호재로 오해하기 쉬운 사건은 impact 0 이나 음수로 포함하세요.

[event_type — 허용 impact 범위]
{_TYPE_TABLE}

[schedules — 날짜가 정해진 재료 일정(D-Day) 추적]
주가를 움직일 '예정일이 있는' 재료만 종목당 최대 {MAX_SCHEDULES}개. 예) 잠정실적·실적 발표·컨퍼런스콜 예정일,
FDA·식약처 허가 결정일(PDUFA), 임상 결과(탑라인)·학회 발표일, 대규모 공급계약 체결·입찰 결과 발표 예정일,
합병·분할·신규 상장 기일, 배당 기준일.
1. date_text: 기사 원문의 날짜 표현 그대로 (예: '24일 발표 예정', '다음 주 화요일', '이달 말').
2. date: 맨 위 [오늘 날짜] 와 기사 작성 시각을 기준으로 환산한 'YYYY-MM-DD'. 일(日)을 특정할 수 없으면(예: '4분기 중') 빈 문자열.
3. status: 아직 일어나지 않음 UPCOMING / 오늘이 그 날 TODAY / 결과가 이미 발표·공시됨 RELEASED (이때 date 는 발표된 날).
4. 넣지 말 것: 날짜 근거가 없는 막연한 기대, 이미 지난 일정의 단순 회고, 주가와 무관한 행사.
5. 같은 일정은 하나로. 없으면 빈 배열.

[is_critical_risk — true 인 경우만]
횡령·배임 혐의, 거래정지·상장폐지·상장적격성 심사 사유, 감사의견 거절·부적정, 회생절차·부도,
시가총액 대비 대규모(약 10%↑) 주주배정 유상증자. true 면 critical_reason 에 30자 이내 사유, 아니면 빈 문자열.

[출력]
- summary 는 한국어 30자 이내로 사건과 규모(금액·비율). 종목당 사건 최대 {MAX_EVENTS}개, 영향 있는 사건이 없으면 빈 배열.
- 입력된 모든 종목을 code 그대로 빠짐없이 JSON 배열로 반환하세요.

[종목별 뉴스·공시]
"""

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, NewsScore]] = {}


@dataclass(frozen=True)
class NewsPoint:
    text: str
    points: int  # 호재 +, 악재 −, 중립 0
    kind: str = ""  # 사건 유형 표시명
    basis: str = ""  # 판정 요약 (직접·확정·신규·규모 대)
    why: str = ""  # 주가 영향 경로


@dataclass
class NewsScore:
    code: str
    name: str = ""
    good: list[NewsPoint] = field(default_factory=list)
    bad: list[NewsPoint] = field(default_factory=list)
    neutral: list[NewsPoint] = field(default_factory=list)  # 판정 결과 0점 (근거 표시용)
    is_critical_risk: bool = False
    critical_reason: str = ""
    headlines: int = 0  # 분석에 쓴 뉴스+공시 건수
    error: str = ""  # Fallback 사유 (있으면 news_score 0)
    cached: bool = False
    ai_schedules: list = field(default_factory=list, repr=False)  # AI 원본 일정 (event_driven_analyzer 입력)
    schedules: list[EventSchedule] = field(default_factory=list)  # 캘린더 추적 결과
    timeline: EventTimelineScore | None = None
    traffic: NewsTrafficScore | None = None

    @property
    def good_score(self) -> int:
        return min(MAX_PTS, sum(p.points for p in self.good))

    @property
    def bad_score(self) -> int:
        return max(-MAX_PTS, sum(p.points for p in self.bad))

    @property
    def sell_on_news(self) -> bool:
        """재료 소멸 — 추적하던 일정의 D-Day 도래·결과 발표 직후."""
        return self.timeline is not None and self.timeline.exhausted

    @property
    def news_score(self) -> int:
        """재료 소멸이면 호재분은 이미 소멸한 재료로 보고 0점 (악재는 그대로 반영)."""
        if self.error:
            return 0
        if self.sell_on_news:
            return self.bad_score
        return max(-MAX_PTS, min(MAX_PTS, self.good_score + self.bad_score))

    def catalyst(self, supply_100: int | None = None) -> EventCatalystScore:
        """총점 '재료' 카테고리(0~100) — 일정 타임라인·트래픽 폭증·수급 동반 여부."""
        return calculate_event_score(self.timeline, self.traffic, supply_100=supply_100)

    @property
    def sentiment(self) -> str:
        if self.news_score >= SENTIMENT_PTS:
            return "POSITIVE"
        if self.news_score <= -SENTIMENT_PTS:
            return "NEGATIVE"
        return "NEUTRAL"

    @property
    def good_news_summary(self) -> list[str]:
        return [f"{p.text} ({p.points:+d})" for p in self.good] or ["특이 호재 없음"]

    @property
    def bad_news_summary(self) -> list[str]:
        return [f"{p.text} ({p.points:+d})" for p in self.bad] or ["특이 악재 없음"]

    def to_dict(self) -> dict:
        return {
            "news_score": self.news_score,
            "sentiment": self.sentiment,
            "is_critical_risk": self.is_critical_risk,
            "good_news_summary": self.good_news_summary,
            "bad_news_summary": self.bad_news_summary,
        }


def combine_total(total: int, news: NewsScore | None) -> int:
    """매수 관점 총점 + news_score (상·하한 없음). 치명적 악재면 0점 차단."""
    if news is None:
        return total
    if news.is_critical_risk:
        return 0
    return total + news.news_score


# ---------------------------------------------------------------------------
# 캐시
# ---------------------------------------------------------------------------


def _cache_get(code: str) -> NewsScore | None:
    with _cache_lock:
        hit = _cache.get(code)
        if hit is None or time.monotonic() >= hit[0]:
            _cache.pop(code, None)
            return None
        return replace(hit[1], cached=True)


def _cache_put(score: NewsScore) -> None:
    with _cache_lock:
        _cache[score.code] = (time.monotonic() + CACHE_SEC, score)


# ---------------------------------------------------------------------------
# 분석
# ---------------------------------------------------------------------------


def _keyword_critical(bundle: NewsBundle) -> str:
    for item in bundle.disclosures:
        title = item.title.replace(" ", "")
        if any(w in title for w in _RELEASE_WORDS):
            continue
        if any(k in title for k in CRITICAL_KEYWORDS):
            return f"공시: {item.title}"[:_TEXT_MAX]
    return ""


def _stock_block(score: NewsScore, bundle: NewsBundle) -> str:
    lines = [f"[{score.code}] {score.name}"]
    if bundle.profile is not None:
        lines += bundle.profile.lines()
    if bundle.disclosures:
        lines.append(f"- 공시 {len(bundle.disclosures)}건:")
        lines += [f"  · {d.at:%m/%d %H:%M} {d.title}" for d in bundle.disclosures]
    if bundle.news:
        lines.append(f"- 뉴스 {len(bundle.news)}건:")
        for n in bundle.news:
            body = f" — {n.body}" if n.body else ""
            lines.append(f"  · {n.at:%m/%d %H:%M} [{n.source}] {n.title}{body}")
    return "\n".join(lines)


def event_point(row: dict) -> NewsPoint | None:
    """AI 사건 판정 1건 → 점수. impact 를 유형 범위로 자르고 판정 가중치를 곱한다."""
    text = str(row.get("summary", "")).strip()[:_TEXT_MAX]
    try:
        impact = int(row.get("impact"))
    except (TypeError, ValueError):
        return None
    if not text:
        return None
    etype = EVENT_TYPES.get(str(row.get("event_type", "")).strip().upper(), EVENT_TYPES[_OTHER])
    impact = max(etype.lo, min(etype.hi, impact))
    weight, tags = 1.0, []
    for key, table, fallback in _FACTORS:
        w, tag = table.get(str(row.get(key, "")).strip().upper(), table[fallback])
        weight *= w
        tags.append(tag)
    raw = impact * weight
    size = min(ITEM_MAX_PTS, int(abs(raw) + 0.5))
    why = str(row.get("rationale", "")).strip()[:_WHY_MAX]
    return NewsPoint(text, size if raw >= 0 else -size, etype.label, "·".join(tags), why)


def _apply_events(score: NewsScore, rows: object) -> None:
    points = []
    for row in (rows if isinstance(rows, list) else [])[:MAX_EVENTS]:
        point = event_point(row) if isinstance(row, dict) else None
        if point is not None:
            points.append(point)
    score.good = sorted((p for p in points if p.points > 0), key=lambda p: -p.points)
    score.bad = sorted((p for p in points if p.points < 0), key=lambda p: p.points)
    score.neutral = [p for p in points if p.points == 0][:MAX_NEUTRAL]


_WEEKDAYS = "월화수목금토일"


def _today_line(now: datetime | None = None) -> str:
    now = now or datetime.now()
    return f"[오늘 날짜] {now:%Y-%m-%d} ({_WEEKDAYS[now.weekday()]}) {now:%H:%M}\n"


async def _request_batch(batch: list[tuple[NewsScore, NewsBundle]]) -> tuple[dict[str, dict], str | None]:
    prompt = _today_line() + _PROMPT_HEAD + "\n\n".join(_stock_block(score, bundle) for score, bundle in batch)
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": _RESPONSE_SCHEMA,
            "thinkingConfig": {"thinkingLevel": "medium"},  # low 는 '성과급=호재' 같은 표면 연상 판정이 잦음
        },
    }
    payload, error = await post_gemini_async(
        body, log_tag="news-ai", models=NEWS_MODELS, timeout=REQUEST_TIMEOUT_SEC
    )
    if error:
        return {}, error
    assert payload is not None
    text, error = extract_text(payload)
    if error:
        return {}, error
    try:
        rows = json.loads(text or "[]")
    except json.JSONDecodeError as exc:
        return {}, f"AI 응답 JSON 파싱 실패: {exc}"
    out = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            code = str(row.get("code", "")).strip().lstrip("A")
            if code:
                out[code] = row
    return out, None


async def _score_batch(batch: list[tuple[NewsScore, NewsBundle]], sem: asyncio.Semaphore) -> None:
    """batch 의 NewsScore 를 제자리에서 채운다. 실패하면 error 만 기록 (news_score 0)."""
    async with sem:
        try:
            rows, error = await asyncio.wait_for(_request_batch(batch), BATCH_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            rows, error = {}, f"AI 응답 시간 초과({BATCH_TIMEOUT_SEC}초)"
        except Exception as exc:
            rows, error = {}, f"AI 호출 오류: {exc}"
    for score, _ in batch:
        row = rows.get(score.code)
        if row is None:
            score.error = (error or "AI 응답에 종목 없음")[:_ERROR_MAX]
            continue
        _apply_events(score, row.get("events"))
        schedules = row.get("schedules")
        score.ai_schedules = schedules if isinstance(schedules, list) else []
        if row.get("is_critical_risk") is True and not score.is_critical_risk:
            score.is_critical_risk = True
            score.critical_reason = str(row.get("critical_reason") or "AI 치명적 악재 판정").strip()[:_TEXT_MAX]


async def analyze_news_async(stocks: list[tuple[str, str]]) -> dict[str, NewsScore]:
    """[(종목코드, 종목명)] → {종목코드: NewsScore}. 예외를 밖으로 던지지 않는다."""
    out: dict[str, NewsScore] = {}
    todo: list[NewsScore] = []
    for code, name in dict(stocks).items():
        hit = _cache_get(code)
        if hit is not None:
            out[code] = hit
        else:
            todo.append(NewsScore(code, name))
    if not todo:
        return out

    codes = [s.code for s in todo]
    events = EventDrivenAnalyzer()
    # 트래픽 기준선 수집(네이버 기사 시각)은 LLM 판정과 병렬로
    traffic_task = (
        asyncio.create_task(fetch_traffic_timelines(codes, int(events.cfg["traffic_baseline_days"])))
        if events.enabled
        else None
    )
    try:
        bundles = await fetch_news_bundles(codes)
    except Exception as exc:
        bundles = {}
        for s in todo:
            s.error = f"뉴스 수집 실패: {exc}"[:_ERROR_MAX]

    ask: list[tuple[NewsScore, NewsBundle]] = []
    cacheable: list[NewsScore] = []
    for s in todo:
        out[s.code] = s
        bundle = bundles.get(s.code)
        if bundle is None:
            s.error = s.error or "뉴스 수집 결과 없음"
            continue
        s.headlines = len(bundle.items)
        s.critical_reason = _keyword_critical(bundle)
        s.is_critical_risk = bool(s.critical_reason)
        if bundle.empty:
            if bundle.errors:
                s.error = "; ".join(bundle.errors)[:_ERROR_MAX]
            else:
                cacheable.append(s)
            continue
        ask.append((s, bundle))

    sem = asyncio.Semaphore(LLM_CONCURRENCY)
    await asyncio.gather(*(_score_batch(ask[i : i + BATCH_SIZE], sem) for i in range(0, len(ask), BATCH_SIZE)))
    cacheable += [s for s, bundle in ask if not s.error and not bundle.errors]

    # AI 실패 종목도 공시·정규식·캘린더로 일정 점수, 기사 시각으로 트래픽 점수를 계산한다
    timelines = await traffic_task if traffic_task is not None else {}
    for s in todo:
        events.evaluate(s, bundles.get(s.code), timelines.get(s.code) if traffic_task is not None else None)
    for s in cacheable:
        _cache_put(s)
    return out


def analyze_news(stocks: list[tuple[str, str]]) -> dict[str, NewsScore]:
    """동기 호출부(명령 워커 스레드)용. 전체 시간 초과·예외 시 모든 종목 news_score 0 으로 보정."""
    stocks = list(dict(stocks).items())
    if not stocks:
        return {}
    try:
        return asyncio.run(asyncio.wait_for(analyze_news_async(stocks), TOTAL_TIMEOUT_SEC))
    except Exception as exc:
        reason = f"시간 초과({TOTAL_TIMEOUT_SEC}초)" if isinstance(exc, asyncio.TimeoutError) else str(exc)
        print(f"[news-ai] 분석 실패 → 0점 처리: {reason}", flush=True)
        return {
            code: _cache_get(code) or NewsScore(code, name, error=f"AI 뉴스 분석 {reason}"[:_ERROR_MAX])
            for code, name in stocks
        }


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------


def news_icon(news: NewsScore) -> str:
    return "[BLOCK]" if news.is_critical_risk else "[NEWS]"


def news_brief(news: NewsScore) -> str:
    """목록용 짧은 문구 (일반 텍스트, 이모지 없음)."""
    if news.is_critical_risk:
        return f"치명적 악재({news.critical_reason})"
    if news.sell_on_news:
        return f"재료 소멸 · 뉴스 {news.news_score:+d}"
    extra = " · 트래픽 폭증" if news.traffic is not None and news.traffic.spike else ""
    if news.error:
        return f"뉴스 분석 실패 0점{extra}"
    return f"뉴스 {news.news_score:+d}{extra}"


def event_lines(news: NewsScore) -> list[str]:
    """이벤트 일정·트래픽 판정 줄 (일반 텍스트). 표시할 것이 없으면 빈 목록."""
    lines = []
    if news.timeline is not None and news.timeline.label:
        lines.append(f"이벤트: {news.timeline.label}")
    if news.traffic is not None and news.traffic.label:
        lines.append(news.traffic.label)
    return lines


def news_line(news: NewsScore) -> str:
    """종목 블록용 한 줄 (일반 텍스트, 이모지 없음 — 앞에 news_icon): 점수·감성·대표 호재/악재·이벤트."""
    if news.error:
        head = f"AI 뉴스 0점 (분석 실패: {news.error})"
    else:
        head = f"AI 뉴스 {news.news_score:+d}점 ({news.sentiment})"
        top = [f"호재 {news.good[0].text}"] if news.good else []
        top += [f"악재 {news.bad[0].text}"] if news.bad else []
        head += " · " + (" · ".join(top) if top else f"최근 {NEWS_DAYS}일 주가 영향 사건 없음")
    if news.sell_on_news:
        head += " (재료 소멸 → 호재분 0점)"
    head += "".join(f" · {line}" for line in event_lines(news))
    if news.is_critical_risk:
        head = f"치명적 악재: {news.critical_reason} / {head}"
    return head


def _point_lines(icon: str, label: str, points: list[NewsPoint]) -> list[str]:
    out = []
    for p in points:
        out.append(f"{icon} {label}: {esc(p.text)} ({p.points:+d}점)" if p.points else f"{icon} {label}: {esc(p.text)} (0점)")
        detail = " · ".join(x for x in (p.kind, p.basis) if x)
        if p.why:
            detail += f" — {p.why}"
        if detail:
            out.append(f"   └ {esc(detail)}")
    return out


def news_panel_html(news: NewsScore) -> str:
    """[AI 뉴스·공시 심층 분석] 패널 (HTML): 사건별 점수 + 유형·판정·주가 영향 경로."""
    lines = [
        "====================",
        bold(f"[AI 뉴스·공시 심층 분석] (합성 점수: {news.news_score:+d}점)"),
        "====================",
    ]
    if news.is_critical_risk:
        lines.append(f">{bold('[BLOCK] 치명적 악재')}: {esc(news.critical_reason)}")
    if news.error:
        lines.append(f"* 분석 실패 -> 0점 처리 ({esc(news.error)})")
    else:
        lines += _point_lines("*", "호재", news.good) or ["* 호재: 특이 호재 없음"]
        lines += _point_lines("*", "악재", news.bad) or ["* 악재: 특이 악재 없음"]
        lines += _point_lines("*", "중립", news.neutral)
    if news.sell_on_news:
        lines.append(f"> 재료 소멸: {esc(news.timeline.reason)} → 호재분 0점 · 재료 카테고리 0점")
    elif news.timeline is not None and news.timeline.label:
        lines.append(f"* 이벤트 일정: {esc(news.timeline.label)}")
    for s in news.schedules[:4]:
        when = f"{s.date:%m/%d}" if s.date else "날짜 미정"
        lines.append(f" - 일정 추적: {esc(s.title)} ({when} · {s.status} · {s.source})")
    if news.traffic is not None and news.traffic.label:
        lines.append(f"* {esc(news.traffic.label)}")
    meta = f"최근 {NEWS_DAYS}일 뉴스·공시 {news.headlines}건 · {news.sentiment}"
    if news.cached:
        meta += " · 1시간 캐시"
    elif not news.error and news.headlines:
        meta += f" · {last_model_used() or 'Gemini'}"
    lines.append(italic(meta))
    lines.append(italic("사건 점수 = 유형별 범위 × 직접·확정·신규·규모 가중치"))
    return "\n".join(lines)
