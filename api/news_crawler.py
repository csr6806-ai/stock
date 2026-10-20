"""종목 뉴스·공시 수집 (네이버 증권 모바일 API, 인증 불필요) — httpx 비동기.

  뉴스: m.stock.naver.com/api/news/stock/{code}        제목 + 본문 앞부분 요약 · 언론사 · 시각
  공시: m.stock.naver.com/api/stock/{code}/disclosure  거래소(KOSCOM) 공시 제목 · 시각
  개요: m.stock.naver.com/api/stock/{code}/integration 시가총액·PER·52주 고저·컨센서스 목표가·증권사 리포트 제목
        m.stock.naver.com/api/stock/{code}/price       최근 일봉 (당일·5거래일 등락률)
최근 NEWS_DAYS 일 이내 항목만, 각각 최신 MAX_ITEMS 건. 한쪽 조회가 실패하면 errors 에 남기고 빈 목록으로 둔다.
개요(profile)는 AI 가 사건 규모·선반영 여부를 판단하는 보조 자료라 실패해도 errors 에 남기지 않는다 (None).
키움 REST 가 아니므로 http_gate(초당 4건 제한)를 거치지 않고, 동시 요청 수는 CONCURRENCY 종목으로 제한한다.
"""

from __future__ import annotations

import asyncio
import html
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import httpx

NEWS_URL = "https://m.stock.naver.com/api/news/stock/{code}"
DISCLOSURE_URL = "https://m.stock.naver.com/api/stock/{code}/disclosure"
INTEGRATION_URL = "https://m.stock.naver.com/api/stock/{code}/integration"
PRICE_URL = "https://m.stock.naver.com/api/stock/{code}/price"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"}
TIMEOUT_SEC = 10.0
CONCURRENCY = 4
NEWS_DAYS = 3
MAX_ITEMS = 10
PRICE_DAYS = 5
_BODY_MAX = 160
_PROFILE_KEYS = {
    "marketValue": "시총",
    "per": "PER",
    "cnsPer": "추정PER",
    "lowPriceOf52Weeks": "52주 최저",
    "highPriceOf52Weeks": "52주 최고",
}


@dataclass(frozen=True)
class NewsItem:
    kind: str  # 뉴스 / 공시
    title: str
    at: datetime
    source: str = ""
    body: str = ""


@dataclass
class StockProfile:
    """AI 판단 보조용 종목 개요 (값은 네이버 표기 문자열 그대로)."""

    facts: dict[str, str] = field(default_factory=dict)  # 시총·PER·52주 고저 …
    price: str = ""  # 현재가
    target_price: str = ""  # 컨센서스 평균 목표가
    day_pct: float | None = None
    period_pct: float | None = None  # PRICE_DAYS 거래일 등락률
    researches: list[str] = field(default_factory=list)  # 최근 증권사 리포트 "증권사: 제목"

    def lines(self) -> list[str]:
        head = [f"{k} {v}" for k, v in self.facts.items()]
        moves = []
        if self.day_pct is not None:
            moves.append(f"당일 {self.day_pct:+.2f}%")
        if self.period_pct is not None:
            moves.append(f"{PRICE_DAYS}거래일 {self.period_pct:+.2f}%")
        out = []
        if head:
            out.append("- 개요: " + " · ".join(head))
        if self.price or moves:
            price = f"현재가 {self.price}" if self.price else ""
            if self.price and self.target_price:
                price += f" (컨센서스 목표가 {self.target_price})"
            out.append("- 최근 주가: " + " · ".join(x for x in (price, *moves) if x))
        if self.researches:
            out.append("- 최근 증권사 리포트: " + " / ".join(self.researches))
        return out


@dataclass
class NewsBundle:
    code: str
    news: list[NewsItem] = field(default_factory=list)
    disclosures: list[NewsItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    profile: StockProfile | None = None

    @property
    def items(self) -> list[NewsItem]:
        return self.disclosures + self.news

    @property
    def empty(self) -> bool:
        return not self.news and not self.disclosures


def _clean(text: object) -> str:
    return " ".join(html.unescape(str(text or "")).split())


def _err_text(exc: BaseException) -> str:
    return str(exc) or exc.__class__.__name__


async def _get_json(client: httpx.AsyncClient, url: str, page_size: int = MAX_ITEMS) -> object:
    response = await client.get(url, params={"pageSize": page_size, "page": 1})
    response.raise_for_status()
    return response.json()


def _num(text: object) -> float | None:
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None


async def _fetch_news(client: httpx.AsyncClient, code: str, since: datetime) -> list[NewsItem]:
    """같은 사건을 묶은 기사 묶음(cluster) 목록 → 펼쳐서 제목 중복 제거."""
    data = await _get_json(client, NEWS_URL.format(code=code))
    out: list[NewsItem] = []
    seen: set[str] = set()
    for cluster in data if isinstance(data, list) else []:
        rows = cluster.get("items") if isinstance(cluster, dict) else None
        for row in rows or []:
            title = _clean(row.get("titleFull") or row.get("title"))
            try:
                at = datetime.strptime(str(row.get("datetime")), "%Y%m%d%H%M")
            except ValueError:
                continue
            if not title or title in seen or at < since:
                continue
            seen.add(title)
            out.append(NewsItem("뉴스", title, at, _clean(row.get("officeName")), _clean(row.get("body"))[:_BODY_MAX]))
    out.sort(key=lambda item: item.at, reverse=True)
    return out[:MAX_ITEMS]


async def _fetch_disclosures(client: httpx.AsyncClient, code: str, since: datetime) -> list[NewsItem]:
    data = await _get_json(client, DISCLOSURE_URL.format(code=code))
    out: list[NewsItem] = []
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        title = _clean(row.get("title"))
        try:
            at = datetime.fromisoformat(str(row.get("datetime")))
        except ValueError:
            continue
        if title and at >= since:
            out.append(NewsItem("공시", title, at, _clean(row.get("author"))))
    return out[:MAX_ITEMS]


async def _fetch_profile(client: httpx.AsyncClient, code: str, since: datetime) -> StockProfile | None:
    info, prices = await asyncio.gather(
        _get_json(client, INTEGRATION_URL.format(code=code)),
        _get_json(client, PRICE_URL.format(code=code), PRICE_DAYS + 1),
        return_exceptions=True,
    )
    profile = StockProfile()
    if isinstance(info, dict):
        for row in info.get("totalInfos") or []:
            label = _PROFILE_KEYS.get(row.get("code")) if isinstance(row, dict) else None
            if label:
                profile.facts[label] = _clean(row.get("value"))
        consensus = info.get("consensusInfo")
        if isinstance(consensus, dict) and consensus.get("priceTargetMean"):
            profile.target_price = _clean(consensus["priceTargetMean"])
        since_day = since.strftime("%Y%m%d")
        for row in info.get("researches") or []:
            if isinstance(row, dict) and str(row.get("wdt", "")) >= since_day:
                profile.researches.append(f"{_clean(row.get('bnm'))}: {_clean(row.get('tit'))}")
    if isinstance(prices, list) and prices:
        closes = [_num(row.get("closePrice")) for row in prices if isinstance(row, dict)]
        profile.price = _clean(prices[0].get("closePrice")) if isinstance(prices[0], dict) else ""
        profile.day_pct = _num(prices[0].get("fluctuationsRatio")) if isinstance(prices[0], dict) else None
        if len(closes) > PRICE_DAYS and closes[0] and closes[PRICE_DAYS]:
            profile.period_pct = (closes[0] / closes[PRICE_DAYS] - 1) * 100
    if not profile.facts and not profile.price:
        return None
    return profile


async def fetch_stock_news(client: httpx.AsyncClient, code: str, sem: asyncio.Semaphore) -> NewsBundle:
    bundle = NewsBundle(code)
    since = datetime.now() - timedelta(days=NEWS_DAYS)
    async with sem:
        news, disclosures, profile = await asyncio.gather(
            _fetch_news(client, code, since),
            _fetch_disclosures(client, code, since),
            _fetch_profile(client, code, since),
            return_exceptions=True,
        )
    if not isinstance(profile, BaseException):
        bundle.profile = profile
    if isinstance(news, BaseException):
        bundle.errors.append(f"뉴스 조회 실패: {_err_text(news)}")
    else:
        bundle.news = news
    if isinstance(disclosures, BaseException):
        bundle.errors.append(f"공시 조회 실패: {_err_text(disclosures)}")
    else:
        bundle.disclosures = disclosures
    return bundle


TRAFFIC_PAGE_SIZE = 50  # 네이버 모바일 뉴스 API 최대 (100 은 거부)
TRAFFIC_MAX_PAGES = 4


async def fetch_news_timestamps(client: httpx.AsyncClient, code: str, days: int) -> tuple[list[datetime], bool]:
    """(최근 days 일 기사 시각 — 제목+시각 중복 제거·최신순, 기준 기간 전체를 덮었는지).
    페이지는 시간순이 아니고 서로 겹치며, 덜 찬 페이지 뒤에도 기사가 이어진다 (실측: 3쪽 40건 → 4쪽 50건).
    그래서 '덮었다' = days 일 이전 기사에 도달했거나 빈 페이지가 나옴. 최대 TRAFFIC_MAX_PAGES 쪽에서 멈추면 False
    (대형주 — 기준선은 수집된 범위로만 계산)."""
    since = datetime.now() - timedelta(days=days)
    seen: set[tuple[str, datetime]] = set()
    for page in range(1, TRAFFIC_MAX_PAGES + 1):
        response = await client.get(NEWS_URL.format(code=code), params={"pageSize": TRAFFIC_PAGE_SIZE, "page": page})
        response.raise_for_status()
        data = response.json()
        rows = [row for cluster in data if isinstance(cluster, dict) for row in cluster.get("items") or []]
        oldest = None
        for row in rows:
            try:
                at = datetime.strptime(str(row.get("datetime")), "%Y%m%d%H%M")
            except ValueError:
                continue
            oldest = at if oldest is None else min(oldest, at)
            if at >= since:
                seen.add((_clean(row.get("titleFull") or row.get("title")), at))
        if not rows or (oldest is not None and oldest < since):
            return sorted((at for _, at in seen), reverse=True), True
    return sorted((at for _, at in seen), reverse=True), False


TRAFFIC_CACHE_SEC = 600


@dataclass
class _TrafficEntry:
    fetched: float  # time.monotonic()
    stamps: deque[datetime]  # 최신순
    complete: bool


class TrafficCache:
    """종목별 기사 시각 슬라이딩 윈도(deque, 최신순) + TTL.
    TTL 안의 재요청은 네이버를 다시 부르지 않고, 꺼낼 때 기준 기간보다 오래된 시각은 버린다."""

    def __init__(self, ttl_sec: float = TRAFFIC_CACHE_SEC) -> None:
        self.ttl = ttl_sec
        self._lock = threading.Lock()
        self._entries: dict[str, _TrafficEntry] = {}

    def get(self, code: str, days: int, now: float | None = None) -> tuple[list[datetime], bool] | None:
        now = time.monotonic() if now is None else now
        since = datetime.now() - timedelta(days=days)
        with self._lock:
            entry = self._entries.get(code)
            if entry is None or now - entry.fetched >= self.ttl:
                return None
            while entry.stamps and entry.stamps[-1] < since:
                entry.stamps.pop()
            return list(entry.stamps), entry.complete

    def put(self, code: str, stamps: list[datetime], complete: bool, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            self._entries[code] = _TrafficEntry(now, deque(sorted(stamps, reverse=True)), complete)


traffic_cache = TrafficCache()


async def fetch_traffic_timelines(codes: list[str], days: int) -> dict[str, tuple[list[datetime], bool] | None]:
    """종목코드별 (기사 시각 목록, 기준 기간 전체 수집 여부). 실패한 종목은 None (예외를 밖으로 던지지 않는다).
    TrafficCache 에 TTL 안의 결과가 있으면 다시 수집하지 않는다."""
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(client: httpx.AsyncClient, code: str) -> tuple[str, tuple[list[datetime], bool] | None]:
        hit = traffic_cache.get(code, days)
        if hit is not None:
            return code, hit
        async with sem:
            try:
                stamps, complete = await fetch_news_timestamps(client, code, days)
            except Exception as exc:
                print(f"[news-traffic] {code} 기사 시각 수집 실패: {_err_text(exc)}", flush=True)
                return code, None
        traffic_cache.put(code, stamps, complete)
        return code, (stamps, complete)

    async with httpx.AsyncClient(headers=HEADERS, timeout=TIMEOUT_SEC) as client:
        pairs = await asyncio.gather(*(one(client, code) for code in dict.fromkeys(codes)))
    return dict(pairs)


async def fetch_news_bundles(codes: list[str]) -> dict[str, NewsBundle]:
    """종목코드별 최근 뉴스·공시. 예외를 밖으로 던지지 않는다 (실패는 bundle.errors)."""
    sem = asyncio.Semaphore(CONCURRENCY)
    async with httpx.AsyncClient(headers=HEADERS, timeout=TIMEOUT_SEC) as client:
        bundles = await asyncio.gather(*(fetch_stock_news(client, code, sem) for code in dict.fromkeys(codes)))
    return {b.code: b for b in bundles}
