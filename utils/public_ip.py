"""공인 IP 조회 (키움 Open API IP 등록 확인용)."""

from __future__ import annotations

import threading
import time

import requests

_CACHE_TTL_SEC = 120
_lock = threading.Lock()
_cached_at = 0.0
_cached_ip: str | None = None

_IP_SERVICES = (
    "https://api.ipify.org?format=text",
    "https://ifconfig.me/ip",
)


def get_public_ip(*, force_refresh: bool = False) -> str | None:
    global _cached_at, _cached_ip
    now = time.monotonic()
    with _lock:
        if (
            not force_refresh
            and _cached_ip
            and now - _cached_at < _CACHE_TTL_SEC
        ):
            return _cached_ip

    ip: str | None = None
    for url in _IP_SERVICES:
        try:
            response = requests.get(url, timeout=5)
            response.raise_for_status()
            candidate = response.text.strip()
            if candidate and len(candidate) <= 45:
                ip = candidate
                break
        except requests.RequestException:
            continue

    with _lock:
        _cached_ip = ip
        _cached_at = now
    return ip


def append_public_ip_to_message(message: str) -> str:
    """오류 안내 등에 현재 공인 IP를 덧붙인다 (중복 방지)."""
    text = message.rstrip()
    if not text:
        return text
    if "현재 공인 IP" in text or "현재 IP:" in text:
        return text
    ip = get_public_ip()
    if not ip:
        return text
    return f"{text}\n\n현재 공인 IP: {ip}\n(키움 Open API IP 등록 여부 확인)"


def format_public_ip_reply() -> str:
    ip = get_public_ip(force_refresh=True)
    if not ip:
        return "공인 IP를 조회하지 못했습니다. 네트워크 연결을 확인해 주세요."
    return f"현재 공인 IP: {ip}"
