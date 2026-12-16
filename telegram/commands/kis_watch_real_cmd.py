"""kis watch real — 타사 계좌(한투·삼증 등) 한투 API 시세·KIS 종합점수."""

from __future__ import annotations

import threading
from collections.abc import Callable

from kis.kis_external_portfolio import analyze_external_account_kis, calculate_external_portfolio_kis
from kis.kis_session import is_logged_in
from telegram.commands import watch_real_cmd
from telegram.commands.recm_cmd import start_locked
from telegram.tel_send import edit_message, flush_outbound, send_message, send_message_get_id
from trading.external_account import ExternalAccountError, manager
from trading.portfolio_advisor import diagnose_account, diagnose_portfolio
from trading.report_format import format_external_account_report, format_external_analysis_report
from trading.signal_log import record_external_snapshot


def _kis_usage_tail() -> str:
    return (
        "kis watch real — 등록 계좌 목록 (한투·삼증 등 공용 JSON)\n"
        "  kis watch real {계좌} [noai] — 한투 API 시세 + AI 계좌 점검\n"
        "  kis watch real anal {계좌} — KIS 종합점수 + 수익률 우선 액션\n"
        "  kis watch real 한투 sync — 실잔고↔JSON 드리프트 dry-run\n"
        "  kis watch real 한투 sync apply — 실잔고로 JSON 반영\n"
        "  kis watch real 한투 sync apply force — 실잔고 0건이어도 JSON 비우기\n"
        "  kis watch real {계좌} add/set/qty/del/list/clear — watch real 과 동일 저장소"
    )


def _relabel(text: str) -> str:
    if not text:
        return text
    return (
        text.replace("watch real anal", "kis watch real anal")
        .replace("watch real", "kis watch real")
        .replace("키움 현재가", "한투 API 시세")
    )


def handle_kis_watch_real(rest: str) -> str:
    """rest: 'watch real' 제거 후 나머지."""
    tokens = rest.split()
    if not tokens:
        return _relabel(watch_real_cmd._accounts_text()) + "\n\n" + _kis_usage_tail()
    if tokens[0].lower() in ("anal", "analyze") and len(tokens) == 2:
        return _analyze(tokens[1])
    account_query, sub = tokens[0], (tokens[1].lower() if len(tokens) > 1 else "")
    args = tokens[2:]
    if sub == "sync":
        apply = bool(args) and args[0].lower() == "apply"
        force = apply and len(args) >= 2 and args[1].lower() == "force"
        return _sync(account_query, apply=apply, force=force)
    if sub in ("", "noai") and not args:
        return _evaluate(account_query, with_ai=sub != "noai")
    return _relabel(watch_real_cmd.handle_watch_real(rest))


def _sync(account_query: str, *, apply: bool, force: bool = False) -> str:
    err = _require_kis()
    if err:
        return err
    from kis.kis_external_sync import (
        apply_sync,
        assert_sync_account,
        diff_holdings,
        fetch_kis_holdings,
        format_diff_report,
    )
    from kis.kis_session import KisSessionError

    try:
        account = assert_sync_account(account_query)
        live = fetch_kis_holdings()
        before = manager.holdings(account)
        if apply:
            try:
                _, diffs = apply_sync(account, live, force=force)
            except KisSessionError as exc:
                if "실잔고 0건" in str(exc) and not force:
                    return format_diff_report(
                        account,
                        diff_holdings(before, live),
                        applied=False,
                        json_count=len(before),
                        live_count=len(live),
                        empty_live_blocked=True,
                    )
                raise
            return format_diff_report(
                account, diffs, applied=True, json_count=len(before), live_count=len(live)
            )
        diffs = diff_holdings(before, live)
        return format_diff_report(
            account, diffs, applied=False, json_count=len(before), live_count=len(live)
        )
    except KisSessionError as exc:
        return str(exc)
    except Exception as exc:
        return f"[ERR] sync 실패: {exc}"


def _require_kis() -> str | None:
    if not is_logged_in():
        return "kis login paper | kis login real (한투 시세·채점)"
    return None


def _placeholder_job(account: str, placeholder: str, build: Callable[[], str], fail: str) -> Callable[[], None]:
    def _job() -> None:
        message_id = send_message_get_id(placeholder)

        def _deliver(text: str) -> None:
            flush_outbound()
            body = _relabel(text)
            if message_id:
                edit_message(message_id, body)
            else:
                send_message(body)

        try:
            _deliver(build())
        except ExternalAccountError as exc:
            _deliver(f"[ERR] {exc}")
        except Exception as exc:
            _deliver(f"[ERR] [{account}] {fail}: {exc}")

    return _job


def _evaluate(account_query: str, *, with_ai: bool = True) -> str:
    err = _require_kis()
    if err:
        return err
    try:
        account = watch_real_cmd._account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    count = len(manager.holdings(account))

    def _build() -> str:
        from trading.watch_real_hooks import after_eval

        pf = calculate_external_portfolio_kis(account)
        record_external_snapshot(pf)
        diagnosis = diagnose_portfolio(pf, host=None) if with_ai else None
        report = format_external_account_report(pf, diagnosis)
        after_eval(pf, diagnosis)
        return report

    work = "계좌 정보를 구성하고 AI 종합 점검을 수행 중입니다" if with_ai else "계좌 정보를 구성 중입니다"
    job = _placeholder_job(
        account,
        f"[KIS · {account}] 한투 시세 반영 · {work}… ({count}종목)",
        _build,
        "실시간 평가 실패",
    )
    threading.Thread(target=job, name="kis-watch-real", daemon=True).start()
    return ""


def _analyze(account_query: str) -> str:
    err = _require_kis()
    if err:
        return err
    try:
        account = watch_real_cmd._account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    count = len(manager.holdings(account))

    def _progress(msg: str) -> None:
        # 텔레그램 진행 문구 생략 (비동기 send + 동기 edit 섞이면 리포트 중간에 끼어듦)
        print(f"[kis-watch-real-anal] {msg}", flush=True)

    def _build() -> str:
        from trading.watch_real_gemini import enrich_watch_real_anal
        from trading.watch_real_hooks import after_anal

        # 한투: 실잔고 비어 있는데 JSON 만 남은 경우 분석을 막고 sync 안내
        if account.replace(" ", "") == "한투":
            try:
                from kis.kis_external_sync import diff_holdings, fetch_kis_holdings

                live = fetch_kis_holdings()
                before = manager.holdings(account)
                if before and not live:
                    return (
                        f"[ERR] [{account}] 계좌 분석 중단 — 한투 실잔고 0건 · JSON {len(before)}종목\n"
                        "> kis login real / kis r 로 잔고 확인 후\n"
                        "> kis watch real 한투 sync 또는 sync apply 로 JSON 을 맞춘 뒤 다시 anal"
                    )
                diffs = diff_holdings(before, live)
                if len(diffs) >= max(3, len(before) // 2):
                    print(
                        f"[kis-watch-real-anal] 드리프트 {len(diffs)}건 — JSON 기준으로 분석 계속",
                        flush=True,
                    )
            except Exception as exc:  # noqa: BLE001
                print(f"[kis-watch-real-anal] sync preflight 생략: {exc}", flush=True)

        pf = calculate_external_portfolio_kis(account)
        if not pf.evaluated:
            failed = len(getattr(pf, "failed", []) or [])
            return (
                f"[ERR] [{account}] 계좌 분석 실패: 현재가 조회 성공 종목 0건"
                + (f" (실패 {failed}건)" if failed else "")
            )
        analysis = analyze_external_account_kis(pf, progress=_progress)
        analysis.diagnosis = diagnose_account(analysis)
        enrich_watch_real_anal(analysis, progress=_progress)
        report = format_external_analysis_report(analysis)
        after_anal(analysis)
        return report

    job = _placeholder_job(
        account,
        f"[KIS · {account}] 계좌 분석 중… ({count}종목 · KIS 종합점수)\n"
        "> 한투 시세 → 종합점수(수급·차트) → 수익률 우선 액션 → AI 매매 지시",
        _build,
        "계좌 분석 실패",
    )
    return start_locked("kis-watch-real-anal", job) or ""
