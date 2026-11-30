"""텔레그램 명령·가중치 표시 등에서 공통으로 쓰는 작은 헬퍼."""

from __future__ import annotations

from utils import session


def login_host() -> str | None:
    """로그인되어 있으면 REST host URL, 아니면 None."""
    host = session.get_host_url()
    return host if host and session.get_token() else None


def format_ratio_pct(value: float) -> str:
    """0~1 비율을 % 문자열로 (예: 0.55 → 55%)."""
    pct = value * 100
    return f"{pct:.0f}%" if abs(pct - round(pct)) < 1e-6 else f"{pct:.2f}%"