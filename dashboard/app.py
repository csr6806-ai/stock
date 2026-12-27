"""FastAPI public read-only dashboard — uvicorn dashboard.app:app."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import FastAPI, Form, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

from dashboard import auth
from dashboard import data_loader as loader
from dashboard.version import DASHBOARD_UI_VERSION, dashboard_version_label
from utils.dashboard_events import event_file_mtime, load_dashboard_events

ROOT = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(ROOT / "templates"))

app = FastAPI(title="ai-stock dashboard", docs_url=None, redoc_url=None, openapi_url=None)


def _tpl(request: Request, name: str, *, status_code: int = 200, **ctx) -> Response:
    base = {
        "ui_version": DASHBOARD_UI_VERSION,
        "ui_version_label": dashboard_version_label(),
    }
    base.update(ctx)
    return templates.TemplateResponse(request, name, base, status_code=status_code)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host or "unknown"
    return "unknown"


def _current_user(request: Request) -> str | None:
    return auth.read_session_token(request.cookies.get(auth.COOKIE_NAME))


def _require_user(request: Request) -> str | JSONResponse | RedirectResponse:
    user = _current_user(request)
    if user:
        return user
    accept = request.headers.get("accept", "")
    if "text/html" in accept and not request.url.path.startswith("/api/"):
        return RedirectResponse(url="/login", status_code=303)
    return JSONResponse({"detail": "unauthorized"}, status_code=401)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "ui_version": DASHBOARD_UI_VERSION}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> Response:
    if _current_user(request):
        return RedirectResponse(url="/", status_code=303)
    configured = auth.auth_configured()
    return _tpl(request, "login.html", error="", configured=configured)


@app.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
) -> Response:
    ip = _client_ip(request)
    if auth.login_rate_limited(ip):
        return JSONResponse({"detail": "too many failures"}, status_code=429)
    if not auth.check_credentials(username, password):
        auth.record_login_failure(ip)
        # HTML form retry
        accept = request.headers.get("accept", "")
        if "application/json" in accept:
            return JSONResponse({"detail": "invalid credentials"}, status_code=401)
        return _tpl(
            request,
            "login.html",
            error="아이디 또는 비밀번호가 올바르지 않습니다.",
            configured=auth.auth_configured(),
            status_code=401,
        )
    auth.clear_login_failures(ip)
    resp = RedirectResponse(url="/", status_code=303)
    _set_session_cookie(resp, username.strip())
    return resp


@app.post("/logout")
def logout() -> Response:
    resp = RedirectResponse(url="/login", status_code=303)
    resp.delete_cookie(auth.COOKIE_NAME, path="/")
    return resp


def _set_session_cookie(resp: Response, username: str) -> None:
    resp.set_cookie(
        key=auth.COOKIE_NAME,
        value=auth.issue_session_token(username),
        httponly=True,
        samesite="lax",
        secure=False,  # set True when HTTPS terminates at nginx
        max_age=auth.SESSION_MAX_AGE,
        path="/",
    )


@app.post("/account/password")
async def change_password(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    ip = _client_ip(request)
    if auth.login_rate_limited(ip):
        return JSONResponse({"ok": False, "detail": "시도가 너무 많습니다. 잠시 후 다시 해 주세요."}, status_code=429)
    ok, message = auth.change_dashboard_password(user, current_password, new_password, confirm_password)
    if not ok:
        if message == "현재 비밀번호가 올바르지 않습니다.":
            auth.record_login_failure(ip)
        status = 401 if message == "현재 비밀번호가 올바르지 않습니다." else 400
        return JSONResponse({"ok": False, "detail": message}, status_code=status)
    auth.clear_login_failures(ip)
    resp = JSONResponse({"ok": True, "detail": message})
    _set_session_cookie(resp, user)
    return resp


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    return _tpl(request, "index.html", username=user)


@app.get("/api/overview")
def api_overview(request: Request) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    return JSONResponse(loader.load_overview())


@app.get("/api/events")
def api_events(
    request: Request,
    category: str = "",
    q: str = "",
    limit: int = 100,
) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    cat = (category or "").strip().upper()
    if cat in ("BUY", "SELL"):
        payload = loader.load_trade_fill_events(category=cat, q=q or None, limit=limit)
        return JSONResponse(payload)
    if cat in ("SCHEDULE", "DEPLOY"):
        payload = loader.load_overview_history_events(category=cat, q=q or None, limit=limit)
        return JSONResponse(payload)
    events = load_dashboard_events(category=category or None, q=q or None, limit=limit)
    return JSONResponse({"events": events, "data_warning": "" if events is not None else "empty"})


@app.get("/api/events/stream")
async def api_events_stream(request: Request) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user

    async def gen():
        last_mtime = event_file_mtime()
        # initial ping
        yield "event: ping\ndata: {}\n\n"
        idle = 0
        while True:
            if await request.is_disconnected():
                break
            mtime = event_file_mtime()
            if mtime > last_mtime:
                last_mtime = mtime
                events = load_dashboard_events(limit=20)
                payload = json.dumps({"events": events}, ensure_ascii=False)
                yield f"event: events\ndata: {payload}\n\n"
                idle = 0
            else:
                idle += 1
                if idle >= 5:
                    idle = 0
                    yield "event: ping\ndata: {}\n\n"
            await asyncio.sleep(3)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/positions")
def api_positions(request: Request) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    return JSONResponse(loader.load_positions())


@app.get("/api/analytics")
def api_analytics(request: Request, days: int = 30) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    try:
        payload = loader.load_analytics(days=days)
        return JSONResponse(loader.json_safe(payload))
    except Exception:
        return JSONResponse({"detail": "매매분석 조회 오류"}, status_code=500)


@app.get("/api/review")
def api_review(request: Request, days: int = 7) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    try:
        payload = loader.load_trade_review(days=days)
        return JSONResponse(loader.json_safe(payload))
    except Exception:
        return JSONResponse({"detail": "매매복기 조회 오류"}, status_code=500)


@app.get("/api/external-accounts")
def api_external_accounts(request: Request, account: str = "all") -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    return JSONResponse(loader.load_external_accounts_analysis(account=account))


@app.get("/api/schedules")
def api_schedules(request: Request) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    return JSONResponse(loader.load_schedules_status())


@app.get("/api/enhancement-history")
def api_enhancement_history(request: Request) -> Response:
    user = _require_user(request)
    if not isinstance(user, str):
        return user
    return JSONResponse(loader.load_enhancement_history())
