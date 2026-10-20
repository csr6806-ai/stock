"""
HTTP 요청 대기소 — 초당 최대 4건, 대기열 내 완전 중복 요청은 1건만 전송.

키움 호스트가 429(호출 한도 초과)를 돌려주면 그 호스트로 가는 요청만 잠시 멈췄다가 같은 요청을 다시 보낸다.
(스레드마다 따로 재시도하면 다른 스레드 요청이 계속 나가 한도 초과가 이어진다. 텔레그램 등 다른 호스트는 계속 전송)

프로그램 내 HTTP는 requests 대신 이 모듈의 get/post/request 를 사용한다.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import requests

MAX_REQUESTS_PER_SECOND = 4
_WINDOW_SEC = 1.0
_RATE_LIMIT_STATUS = 429
_RATE_LIMIT_BACKOFF_SEC = (0.5, 1.0, 2.0, 4.0)

_lock = threading.Lock()
_cond = threading.Condition(_lock)
_queue: deque[str] = deque()
_jobs_by_fp: dict[str, _Job] = {}
_send_times: deque[float] = deque()
_blocked_until: dict[str, float] = {}  # host → 429 대기가 끝나는 monotonic 시각
_worker: threading.Thread | None = None


def _fingerprint(method: str, url: str, **kwargs: Any) -> str:
    headers = kwargs.get("headers") or {}
    parts = [
        method.upper(),
        url,
        json.dumps(kwargs.get("params"), sort_keys=True, default=str)
        if kwargs.get("params") is not None
        else "",
        json.dumps(kwargs.get("json"), sort_keys=True, default=str)
        if kwargs.get("json") is not None
        else "",
        json.dumps(dict(sorted(headers.items())), sort_keys=True, default=str),
    ]
    if kwargs.get("data") is not None:
        parts.append(repr(kwargs["data"]))
    return "|".join(parts)


@dataclass
class _Job:
    fp: str
    method: str
    url: str
    kwargs: dict[str, Any]
    event: threading.Event = field(default_factory=threading.Event)
    response: requests.Response | None = None
    error: BaseException | None = None
    retries: int = 0

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc


def _ensure_worker() -> None:
    global _worker
    if _worker is not None and _worker.is_alive():
        return
    _worker = threading.Thread(target=_worker_loop, name="http-gate", daemon=True)
    _worker.start()


def _wait_for_rate_slot() -> None:
    while True:
        now = time.monotonic()
        while _send_times and now - _send_times[0] >= _WINDOW_SEC:
            _send_times.popleft()
        if len(_send_times) < MAX_REQUESTS_PER_SECOND:
            return
        wait_sec = _WINDOW_SEC - (now - _send_times[0])
        _cond.wait(timeout=max(wait_sec, 0.001))


def _pop_ready_job() -> tuple[_Job | None, float]:
    """429 대기 중이 아닌 호스트의 가장 앞 요청. 없으면 (None, 가장 빨리 풀리는 대기까지 남은 초)."""
    now = time.monotonic()
    wait = _WINDOW_SEC
    for key in list(_queue):
        job = _jobs_by_fp.get(key)
        if job is None:
            _queue.remove(key)
            continue
        until = _blocked_until.get(job.host, 0.0)
        if until <= now:
            _queue.remove(key)
            del _jobs_by_fp[key]
            return job, 0.0
        wait = min(wait, until - now)
    return None, wait


def _retry_after_rate_limit(job: _Job, response: requests.Response) -> bool:
    """키움 429 면 호스트를 잠시 막고 요청을 대기열 맨 앞에 다시 넣는다. 재시도 횟수를 다 쓰면 False."""
    if response.status_code != _RATE_LIMIT_STATUS or not _kiwoom_ip_hint_url(job.url):
        return False
    if job.retries >= len(_RATE_LIMIT_BACKOFF_SEC):
        return False
    backoff = _RATE_LIMIT_BACKOFF_SEC[job.retries]
    job.retries += 1
    api_id = (job.kwargs.get("headers") or {}).get("api-id") or urlsplit(job.url).path
    try:
        detail = str(response.json().get("return_msg") or "").strip()
    except ValueError:
        detail = ""
    print(
        f"[api] {api_id} 429 호출 한도 초과 — 키움 요청 {backoff}초 일시 정지 후 재시도 "
        f"({job.retries}/{len(_RATE_LIMIT_BACKOFF_SEC)})" + (f" · {detail}" if detail else ""),
        flush=True,
    )
    with _cond:
        _blocked_until[job.host] = max(_blocked_until.get(job.host, 0.0), time.monotonic() + backoff)
        key = f"{job.fp}#retry{job.retries}"  # 그사이 같은 요청이 새로 들어왔어도 덮어쓰지 않게
        _jobs_by_fp[key] = job
        _queue.appendleft(key)
        _cond.notify_all()
    return True


def _worker_loop() -> None:
    while True:
        with _cond:
            while True:
                while not _queue:
                    _cond.wait()
                _wait_for_rate_slot()
                job, wait = _pop_ready_job()
                if job is not None:
                    break
                _cond.wait(timeout=max(wait, 0.001))

        retried = False
        try:
            job.response = requests.request(
                job.method,
                job.url,
                **job.kwargs,
            )
            retried = _retry_after_rate_limit(job, job.response)
        except BaseException as exc:
            job.error = exc
        finally:
            if not retried:
                job.event.set()
            with _cond:
                _send_times.append(time.monotonic())
                _cond.notify_all()


def _kiwoom_ip_hint_url(url: str) -> bool:
    """키움 REST 호스트 실패 시에만 공인 IP 등록 안내를 붙인다."""
    lower = url.lower()
    return "kiwoom.com" in lower


def _enqueue(method: str, url: str, **kwargs: Any) -> requests.Response:
    _ensure_worker()
    fp = _fingerprint(method, url, **kwargs)

    with _cond:
        existing = _jobs_by_fp.get(fp)
        if existing is not None:
            job = existing
        else:
            job = _Job(fp=fp, method=method, url=url, kwargs=kwargs)
            _jobs_by_fp[fp] = job
            _queue.append(fp)
            _cond.notify()

    job.event.wait()
    if job.error is not None:
        exc = job.error
        if isinstance(exc, requests.RequestException) and _kiwoom_ip_hint_url(url):
            from utils.public_ip import append_public_ip_to_message

            new_msg = append_public_ip_to_message(str(exc))
            if new_msg != str(exc):
                raise requests.RequestException(new_msg) from exc
        raise exc
    if job.response is None:
        raise RuntimeError("HTTP gate: empty response")
    return job.response


def request(method: str, url: str, **kwargs: Any) -> requests.Response:
    return _enqueue(method, url, **kwargs)


def get(url: str, **kwargs: Any) -> requests.Response:
    return _enqueue("GET", url, **kwargs)


def post(url: str, **kwargs: Any) -> requests.Response:
    return _enqueue("POST", url, **kwargs)
