"""analyze / anal(보유 종목) / analyze_pool — 종목 수급·프로그램·공매도·외국인지분·신용·대차 온디맨드 분석.

명령 워커(telegram-cmd, 단일 스레드)를 막지 않도록 조회는 별도 데몬 스레드에서 실행하고,
결과 리포트는 완료 시 send_message로 전송한다. 동시에 하나의 분석만 실행한다.
news 옵션(analyze {종목} news · anal news): AI 뉴스·공시 점수(±30)를 합성하고 뉴스 패널을 붙인다.
"""

from __future__ import annotations

import threading
from typing import Callable

from telegram.tel_send import send_html_blocks, send_message
from trading.ai_news_analyzer import analyze_news
from trading.kiwoom_tr_manager import FlowData, fetch_flow_data
from trading.smart_score import SmartScore, calculate_smart_score, pool_blocks, report_blocks
from utils import session
from utils.stock_blacklist import normalize_stk_cd
from utils.stock_lookup import lookup_stock_name, resolve_stk_cd

START_MESSAGE = "데이터 조회를 시작합니다. 잠시만 기다려주세요..."
NO_DATA_MESSAGE = "데이터를 불러올 수 없습니다."
MAX_POOL_STOCKS = 20
_PROGRESS_EVERY = 5
USAGE = (
    "사용법: analyze(anal) {종목코드|종목명} [news] (예: analyze 005930, anal 삼성전자 news)\n"
    "  anal [news] — 보유 종목 전체 분석 (보유 현황·수익률·비중 + 수급 점수)\n"
    "  news — AI 뉴스·공시 호재/악재 점수(±30) 합성\n"
    "  analyze_pool(anal_pool) — 관심종목(보유 종목 + gdcrs 감시 종목) 전체 분석"
)

analysis_lock = threading.Lock()


def _login_host() -> str | None:
    host = session.get_host_url()
    return host if session.get_token() and host else None


def _start_background(target: Callable[..., None], *args) -> str:
    if not analysis_lock.acquire(blocking=False):
        return "이미 분석이 진행 중입니다. 완료 후 다시 시도해 주세요."

    def runner() -> None:
        try:
            target(*args)
        except Exception as exc:
            print(f"[analyze] 오류: {exc}", flush=True)
            send_message(f"{NO_DATA_MESSAGE}\n(오류: {exc})")
        finally:
            analysis_lock.release()

    threading.Thread(target=runner, name="analyze", daemon=True).start()
    return START_MESSAGE


def _analyze_one(host: str, stk_cd: str) -> tuple[FlowData, SmartScore | None]:
    data = fetch_flow_data(host, stk_cd, lookup_stock_name(stk_cd, host=host))
    if not data.has_any:
        return data, None
    return data, calculate_smart_score(data)


def _no_data_message(data: FlowData) -> str:
    lines = [f"{NO_DATA_MESSAGE} ({data.label})"]
    if data.errors:
        lines.extend(f"  {tr}: {msg}" for tr, msg in data.errors.items())
    else:
        lines.append("  조회 결과가 비어 있습니다. 종목코드를 확인해 주세요.")
    return "\n".join(lines)


def _run_single(host: str, stk_cd: str, news: bool = False) -> None:
    data, score = _analyze_one(host, stk_cd)
    if score is None:
        send_message(_no_data_message(data))
        return
    news_score = analyze_news([(stk_cd, data.stk_nm)]).get(stk_cd) if news else None
    send_html_blocks(report_blocks(data, score, news_score))


def _pool_codes(host: str) -> list[str]:
    from utils.gdcrs_watchlist import list_items
    from utils.holdings import fetch_held_codes

    codes: list[str] = sorted(fetch_held_codes(host))
    for item in list_items():
        code = normalize_stk_cd(str(item.get("stk_cd", "")))
        if code and code not in codes:
            codes.append(code)
    return codes


def _run_pool(host: str) -> None:
    codes = _pool_codes(host)
    if not codes:
        send_message("분석할 관심종목이 없습니다. (보유 종목 또는 gdcrs 감시 종목 기준)")
        return
    skipped = max(0, len(codes) - MAX_POOL_STOCKS)
    codes = codes[:MAX_POOL_STOCKS]

    results: list[tuple[FlowData, SmartScore]] = []
    failed: list[str] = []
    total = len(codes)
    for idx, code in enumerate(codes, 1):
        data, score = _analyze_one(host, code)
        if score is None:
            failed.append(data.label)
        else:
            results.append((data, score))
        if idx % _PROGRESS_EVERY == 0 and idx < total:
            send_message(f"[analyze] {idx}/{total} 종목 조회 완료")

    if not results:
        send_message(f"{NO_DATA_MESSAGE} (관심종목 {total}종목 모두 조회 실패)")
        return
    send_html_blocks(pool_blocks(results, failed, skipped=skipped))


def handle_analyze(query: str, news: bool = False) -> str:
    host = _login_host()
    if not host:
        return "로그인이 필요합니다."
    if not query.strip():
        return USAGE
    stk_cd, err = resolve_stk_cd(query.strip(), host=host)
    if err or not stk_cd:
        return err or "종목을 찾지 못했습니다."
    reply = _start_background(_run_single, host, stk_cd, news)
    if news and reply == START_MESSAGE:
        return "데이터 조회와 AI 뉴스·공시 분석을 시작합니다. 잠시만 기다려주세요... (뉴스 분석 최대 약 2분)"
    return reply


def handle_analyze_pool() -> str:
    host = _login_host()
    if not host:
        return "로그인이 필요합니다."
    return _start_background(_run_pool, host)


def _run_holdings(host: str, news: bool = False) -> None:
    from trading.holding_analyzer import analyze_holdings, holdings_blocks

    result = analyze_holdings(host, progress=send_message, news=news)
    if not result.results:
        send_message("보유 종목이 없습니다.")
        return
    send_html_blocks(holdings_blocks(result))


def handle_analyze_holdings(news: bool = False) -> str:
    host = _login_host()
    if not host:
        return "로그인이 필요합니다."
    reply = _start_background(_run_holdings, host, news)
    if reply == START_MESSAGE:
        extra = " + AI 뉴스·공시 분석" if news else ""
        return f"보유 종목 분석{extra}을 시작합니다 (잔고 조회 후 종목당 약 5초). 잠시만 기다려주세요..."
    return reply
