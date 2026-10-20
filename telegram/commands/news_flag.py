"""명령 인자의 news 옵션 (AI 뉴스·공시 호재/악재 점수 합성) 분리 — 위치·대소문자 무관."""

from __future__ import annotations

NEWS_FLAG = "news"


def pop_news_flag(args: list[str]) -> tuple[list[str], bool]:
    """(news 를 뺀 인자, news 포함 여부)."""
    rest = [arg for arg in args if arg.lower() != NEWS_FLAG]
    return rest, len(rest) != len(args)
