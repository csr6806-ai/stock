"""조건검색 종목 추천 명령.

  recmchart {조건식} [종목수] [눌림|추세]  차트(기술적 4개 항목) 추천 · perf · bt · help
  recmsd {조건식} [종목수] [후보수]         analyze 종합 점수 기준 수급 분석 추천
  recmtotal {조건식} [종목수] [눌림|추세] [news]  수급55+차트25+섹터5+시황5+유동성5+재료5% 종합 추천 (+ AI 뉴스)
"""

from __future__ import annotations

import html
import threading
from collections.abc import Callable

from telegram.commands.analyze_cmd import analysis_lock
from telegram.commands.news_flag import pop_news_flag
from telegram.tel_send import send_html_blocks, send_message
from trading import recm_sd, recm_total
from trading.recm_backtest import run_backtest
from trading.recm_guide import get_guide_sections
from trading.recm_log import performance_report
from trading.recm_scoring import DEFAULT_STRATEGY, STRATEGIES, parse_strategy
from trading.stock_recommender import (
    DEFAULT_MAX_STOCKS,
    StockScore,
    format_progress,
    recommend,
    report_sections,
)
from utils.condition_names import condition_label
from utils.helpers import login_host as _login_host

_MAX_STOCKS_LIMIT = 100
_BT_DEFAULT_STOCKS = 20
_BT_MAX_STOCKS = 50
_PROGRESS_EVERY = 10
_USAGE = (
    "사용법: recmchart {조건식번호} [최대종목수] [눌림|추세]\n"
    "  예: recmchart 0 · recmchart 0 20 · recmchart 0 20 추세\n"
    "  recmchart perf — 과거 추천 성과 · recmchart bt {조건식번호} [종목수] [눌림|추세] — 백테스트"
)
SD_USAGE = (
    "사용법: recmsd {조건식번호} [최대종목수] [후보수]\n"
    f"  예: recmsd 1 · recmsd 1 20 · recmsd 1 20 5 (기본 {recm_sd.DEFAULT_MAX_STOCKS}종목 · "
    f"후보 {recm_sd.DEFAULT_TOP_N}개, 최대 {recm_sd.MAX_STOCKS_LIMIT}종목)"
)
TOTAL_USAGE = (
    "사용법: recmtotal {조건식번호} [최대종목수] [눌림|추세] [news]\n"
    f"  예: recmtotal 1 · recmtotal 1 20 추세 · recmtotal 1 news (기본 {recm_total.DEFAULT_MAX_STOCKS}종목, "
    f"최대 {recm_total.MAX_STOCKS_LIMIT}종목 · 수급55%+차트25%+섹터5%+시황5%+유동성5%+재료5%, news = AI ±30)\n"
    "  순위: 총점→수급→유동성 · 규칙: 추매불가·CHASE/WEAK_RR/PLAN_FAIL · live시세·세션·신호TTL\n"
    "  채점 후 Gemini: CIO·바스켓·구성비판 · 진입타이밍 · 실보유충돌 · 계획RR (주문 없음)"
)
LEGACY_NOTICE = (
    "recm 명령은 세 가지로 나뉘었습니다.\n"
    "  recmchart {조건식} [종목수] [눌림|추세] — 차트(거래량·이평·RSI·스토캐스틱) 추천\n"
    "  recmsd {조건식} [종목수] [후보수] — 수급 분석(analyze 종합 점수) 추천\n"
    "  recmtotal {조건식} [종목수] [눌림|추세] — 수급55%+차트25%+섹터5%+시황5%+유동성5%+재료5% 종합 추천\n"
    "  recmchart perf · recmchart bt · recmchart help"
)


def _send_pre(text: str) -> None:
    send_message(f"<pre>{html.escape(text)}</pre>", parse_mode="HTML")


def _parse_args(args: list[str], default_max: int, limit: int) -> tuple[int, str] | str:
    """[최대종목수] [전략] 을 순서 무관하게 해석. 오류면 안내 문자열."""
    max_stocks = default_max
    strategy = DEFAULT_STRATEGY
    for arg in args:
        if arg.isdigit():
            if not 1 <= int(arg) <= limit:
                return f"최대종목수는 1~{limit} 사이 숫자로 입력하세요."
            max_stocks = int(arg)
            continue
        parsed = parse_strategy(arg)
        if not parsed:
            return f"알 수 없는 인자: {arg}\n{_USAGE}"
        strategy = parsed
    return max_stocks, strategy


def handle_recm_help(topic: str | None = None) -> str:
    """항목별로 메시지를 나눠 보내고 마지막 섹션을 응답으로 반환."""
    sections = get_guide_sections(topic)
    for section in sections[:-1]:
        send_message(section)
    return sections[-1]


def handle_recm_perf() -> str:
    host = _login_host()
    if not host:
        return "로그인이 필요합니다."
    send_message("recmchart 성과 집계 중 (기록 종목 일봉으로 5·10·20거래일 수익률 갱신)")
    try:
        report = performance_report(host, progress=lambda m: print(m, flush=True))
    except Exception as exc:
        return f"성과 집계 중 오류가 발생했습니다: {exc}"
    _send_pre(report)
    return "recmchart perf 완료"


def handle_recm_bt(cond_seq: str, args: list[str]) -> str:
    host = _login_host()
    if not host:
        return "로그인이 필요합니다."
    if not cond_seq.isdigit():
        return _USAGE
    parsed = _parse_args(args, _BT_DEFAULT_STOCKS, _BT_MAX_STOCKS)
    if isinstance(parsed, str):
        return parsed
    max_stocks, strategy = parsed
    send_message(
        f"[recm bt] {condition_label(cond_seq)} 백테스트 시작 ({STRATEGIES[strategy]}, 최대 {max_stocks}종목, "
        "종목당 약 3~5초 — 과거 1년 일봉·수급 조회)"
    )
    try:
        report = run_backtest(host, cond_seq, max_stocks=max_stocks, strategy=strategy, on_status=send_message)
    except Exception as exc:
        return f"백테스트 중 오류가 발생했습니다: {exc}"
    _send_pre(report)
    return "recmchart bt 완료"


def handle_recmchart(cond_seq: str, args: list[str] | None = None) -> str:
    host = _login_host()
    if not host:
        return "로그인이 필요합니다."
    if not cond_seq.isdigit():
        return _USAGE
    parsed = _parse_args(args or [], DEFAULT_MAX_STOCKS, _MAX_STOCKS_LIMIT)
    if isinstance(parsed, str):
        return parsed
    max_stocks, strategy = parsed

    send_message(
        f"{condition_label(cond_seq)} 차트 추천 분석 시작 ({STRATEGIES[strategy]} 전략, 최대 {max_stocks}종목, "
        "거래량·이평·RSI·스토캐스틱, 종목당 약 1초)"
    )

    def _progress(idx: int, total: int, score: StockScore) -> None:
        print(format_progress(idx, total, score), flush=True)
        if idx % _PROGRESS_EVERY == 0 and idx < total:
            send_message(f"[recm] {idx}/{total} 종목 분석 완료")

    try:
        result = recommend(
            host,
            cond_seq,
            max_stocks=max_stocks,
            strategy=strategy,
            progress=_progress,
            on_status=send_message,
            mode=session.get_trading_mode() or "",
            chart_only=True,
        )
    except Exception as exc:
        return f"차트 추천 중 오류가 발생했습니다: {exc}"
    if result.total_found == 0:
        return f"{condition_label(cond_seq)} 검색 결과 종목이 없습니다."

    send_html_blocks(report_sections(cond_seq, result))

    if not result.ranked:
        return "recmchart 완료 — 추천 가능한 종목이 없습니다."
    best = result.ranked[0]
    return (
        f"recmchart 완료 — 추천: {best.name}({best.code}) 차트 {best.total}/100 "
        f"(성과 기록 {result.logged}종목)"
    )


def start_locked(name: str, job: Callable[[], None]) -> str | None:
    """분석 락을 잡고 백그라운드 실행. 이미 다른 분석 중이면 안내 문자열."""
    if not analysis_lock.acquire(blocking=False):
        return "이미 분석이 진행 중입니다. 완료 후 다시 시도해 주세요."

    def _run() -> None:
        try:
            job()
        except Exception as exc:
            print(f"[{name}] 오류: {exc}", flush=True)
            try:
                from utils.ops_events import record_ops_event

                record_ops_event(name, str(exc), level="error")
            except Exception:
                pass
            send_message(f"[{name}] 실패: {exc}")
        finally:
            analysis_lock.release()

    threading.Thread(target=_run, name=name, daemon=True).start()
    return None


def handle_recmsd(args: list[str]) -> str:
    host = _login_host()
    if not host:
        return "로그인이 필요합니다."
    if not 1 <= len(args) <= 3 or not all(a.isdigit() for a in args):
        return SD_USAGE
    cond_seq = args[0]
    max_stocks = int(args[1]) if len(args) >= 2 else recm_sd.DEFAULT_MAX_STOCKS
    top_n = int(args[2]) if len(args) == 3 else recm_sd.DEFAULT_TOP_N
    if not 1 <= max_stocks <= recm_sd.MAX_STOCKS_LIMIT or top_n < 1:
        return f"최대종목수는 1~{recm_sd.MAX_STOCKS_LIMIT}, 후보수는 1 이상으로 입력하세요."

    def _job() -> None:
        result = recm_sd.run_sd(host, cond_seq, max_stocks=max_stocks, progress=send_message)
        send_html_blocks(recm_sd.sd_blocks(result, top_n))

    busy = start_locked("recmsd", _job)
    if busy:
        return busy
    return (
        f"[recmsd] {condition_label(cond_seq)} 수급 분석 추천을 시작합니다. (최대 {max_stocks}종목 · 후보 {top_n}개, "
        "종목당 약 5초 — analyze 9개 영역 종합 점수순)"
    )


def handle_recmtotal(args: list[str]) -> str:
    host = _login_host()
    if not host:
        return "로그인이 필요합니다."
    args, news = pop_news_flag(args)
    if not args:
        return TOTAL_USAGE
    try:
        from api.condition_catalog import condition_labels, parse_cond_seq_list, refresh_condition_catalog

        refresh_condition_catalog()
        cond_seqs = parse_cond_seq_list(args[0])
        cond_seq = ",".join(cond_seqs)
    except ValueError as exc:
        return f"{exc}\n{TOTAL_USAGE}"
    except Exception as exc:
        return f"조건식 목록 갱신 실패: {exc}"
    parsed = _parse_args(args[1:], recm_total.DEFAULT_MAX_STOCKS, recm_total.MAX_STOCKS_LIMIT)
    if isinstance(parsed, str):
        return parsed.replace(_USAGE, TOTAL_USAGE)
    max_stocks, strategy = parsed

    def _job() -> None:
        result = recm_total.run_total(
            host,
            cond_seq,
            cond_seqs=cond_seqs,
            max_stocks=max_stocks,
            strategy=strategy,
            progress=send_message,
            news=news,
        )
        send_html_blocks(recm_total.total_blocks(result))
        score_guard = recm_total.format_score_divergence_report(result)
        if score_guard:
            send_message(score_guard)
        verify = recm_total.format_intraday_entry_verify(result)
        if verify:
            send_message(verify)

    busy = start_locked("recmtotal", _job)
    if busy:
        return busy
    return (
        f"[recmtotal] {condition_labels(cond_seqs) if len(cond_seqs) > 1 else condition_label(cond_seqs[0])}"
        f" (조건 {cond_seq}) 종합 추천을 시작합니다. ({STRATEGIES[strategy]} 전략 · 최대 {max_stocks}종목, "
        "종목당 약 6초 — 수급55%+차트25%+섹터5%+시황5%+유동성5%+재료5%"
        + (" + AI 뉴스·공시, 치명적 악재 0점 차단)" if news else ")")
    )
