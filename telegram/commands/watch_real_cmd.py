"""watch real — 타사 계좌(한투 등) 수동 보유 잔고 등록·실시간 수익률 (키움 메인 계좌와 분리, 주문 없음).

  watch real                                   등록된 외부 계좌 목록
  watch real {계좌} [noai]                     계좌 정보 — 현재가 조회 → 종목별 손익·비중 (비중 높은 순) + AI 계좌 종합 점검
  watch real anal {계좌}                       계좌 분석 — 종목별 종합 점수 → 수익률 우선 대응 액션 → AI 매매 실행 지시 3줄
                                               (trading/position_action.py · trading/portfolio_advisor.py)
  두 명령 모두 임시 메시지를 먼저 보내고 계산이 끝나면 그 메시지를 결과로 수정한다
  watch real {계좌} list                       등록 잔고 (수량·평단, 시세 조회 없음)
  watch real {계좌} add {종목명|코드} {수량} {평단}   매수분 추가 (같은 종목은 수량 합산·평단 가중평균, 없던 계좌는 새로 생성)
  watch real {계좌} set {종목명|코드} {수량} {평단}  보유 수량·평단 덮어쓰기 (add 와 달리 병합 안 함, 수량 0 이면 삭제)
  watch real {계좌} qty {종목명|코드} {수량}      보유 수량만 수정 (평단 유지)
  watch real {계좌} del {종목명|코드}           종목 삭제
  watch real {계좌} clear                      계좌 삭제
여러 종목은 줄바꿈으로 여러 줄 보내면 줄마다 순차 실행된다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from telegram.commands.recm_cmd import start_locked
from telegram.tel_send import edit_message, flush_outbound, send_message, send_message_get_id
from trading.external_account import (
    ExternalAccountError,
    Lot,
    calculate_external_portfolio,
    manager,
    parse_lot_line,
)
from trading.portfolio_advisor import diagnose_account, diagnose_portfolio
from trading.position_action import analyze_external_account
from trading.report_format import format_external_account_report, format_external_analysis_report
from trading.signal_log import record_external_snapshot
from utils.helpers import login_host as _host
from utils.stock_lookup import find_code_in_index, lookup_stock_name, resolve_stk_cd_query

USAGE = (
    "타사 계좌 실시간 관리 (주문 없음 · 키움 현재가로 평가)\n"
    "  watch real — 등록 계좌 목록\n"
    "  watch real {계좌} [noai] — 계좌 정보: 실시간 수익률·비중 + AI 계좌 종합 점검 (예: watch real 한투 · noai 는 AI 생략)\n"
    "  watch real anal {계좌} — 계좌 분석: 점수+액션(부분익절·정체) · 규칙 soft-exit · AI 긴장/사다리 (예: watch real anal 한투)\n"
    "  watch real {계좌} log [일수] — 당일(기본 1)·N일 jsonl 요약 (스냅샷·펄스·AI)\n"
    "  watch real {계좌} pulse [건수] — 최근 리스크 펄스 조회 (기본 10)\n"
    "  watch real depth | watch real {계좌} depth — 실제 보유 심층·교차계좌 리스크 (시세 조회)\n"
    "  watch real {계좌} list — 등록 잔고\n"
    "  watch real {계좌} add {종목명|코드} {수량} {평단} — 매수분 추가 (예: watch real 한투 add 삼성전자 182 55722)\n"
    "  watch real {계좌} set {종목명|코드} {수량} {평단} — 수량·평단 덮어쓰기 (예: watch real 한투 set 카카오 500 48000)\n"
    "  watch real {계좌} qty {종목명|코드} {수량} — 수량만 수정·평단 유지 (예: watch real 한투 qty 카카오 400)\n"
    "  watch real {계좌} del {종목명|코드} — 종목 삭제\n"
    "  watch real {계좌} clear — 계좌 삭제\n"
    "  watch real timing — 실시간 디바운싱·MTF·선제 청산 현황\n"
    "  (한투 실잔고 sync: kis watch real 한투 sync | sync apply)\n"
    "> add 는 병합 · set/qty 는 기존 종목 정정 (set 수량 0 = del)"
)


def _resolve(query: str) -> tuple[str, str] | str:
    """종목명·코드 → (코드, 종목명). 로그인 전에는 저장된 종목 목록에서 정확히 일치하는 이름만."""
    code, err = resolve_stk_cd_query(query, host=_host())
    if not code:
        code = find_code_in_index(query)
    if not code:
        return f"[ERR] {err or f'종목을 찾을 수 없습니다: {query}'}"
    return code, lookup_stock_name(code, host=_host()) or (query if not query.isdigit() else "")


def handle_watch_real(rest: str) -> str:
    """rest: 'watch real' 뒤 문자열."""
    tokens = rest.split()
    try:
        if not tokens:
            return _accounts_text()
        if tokens[0].lower() in ("timing", "debounce", "mtf") and len(tokens) == 1:
            from realtime.signal_debounce import get_debouncer
            from trading.mtf_filter import format_timing_report

            d = get_debouncer()
            return format_timing_report(debounce_blocked=d.stats.blocked + d.stats.snapshot_blocked)
        if tokens[0].lower() in ("anal", "analyze") and len(tokens) == 2:
            return _analyze(tokens[1])
        if tokens[0].lower() in ("depth", "심층") and len(tokens) == 1:
            return _depth_all()
        account_query, sub = tokens[0], (tokens[1].lower() if len(tokens) > 1 else "")
        args = tokens[2:]
        if sub in ("", "noai") and not args:
            return _evaluate(account_query, with_ai=sub != "noai")
        if sub in ("depth", "심층") and not args:
            return _depth_one(account_query)
        if sub == "log" and len(args) <= 1:
            return _log_summary(account_query, args[0] if args else "1")
        if sub == "pulse" and len(args) <= 1:
            return _pulse_history(account_query, args[0] if args else "10")
        if sub == "list":
            return _list_text(account_query)
        if sub == "add" and args:
            return _add(account_query, " ".join(args))
        if sub in ("set", "edit", "mod", "fix") and args:
            return _set_holding(account_query, " ".join(args))
        if sub in ("qty", "수량", "count") and args:
            return _set_qty(account_query, " ".join(args))
        if sub in ("del", "delete", "remove", "rm") and args:
            return _remove(account_query, " ".join(args))
        if sub == "clear" and not args:
            return _clear(account_query)
    except RuntimeError as exc:
        return f"[ERR] 외부 계좌 저장소 오류: {exc}"
    return USAGE


def _accounts_text() -> str:
    names = manager.account_names()
    if not names:
        return "등록된 타사 계좌가 없습니다.\n" + USAGE
    lines = [f"등록된 타사 계좌 {len(names)}개"]
    for idx, name in enumerate(names, 1):
        info = manager.info(name)
        broker = f" · {info['broker']}" if info.get("broker") else ""
        updated = str(info.get("updated_at") or "")[:16].replace("T", " ")
        lines.append(f"{idx}. {name}{broker} · {len(info.get('holdings') or [])}종목 · 수정 {updated}")
    lines.append(f"> 계좌 정보: watch real {names[0]} · 계좌 분석: watch real anal {names[0]}")
    return "\n".join(lines)


def _account_or_err(query: str) -> str:
    account = manager.find(query)
    if account is None:
        raise ExternalAccountError(f"등록되지 않은 계좌입니다: {query} (등록된 계좌: {', '.join(manager.account_names()) or '없음'})")
    return account


def _depth_all() -> str:
    """전 타사 계좌 교차 리스크 + 계좌별 심층(시세 필요)."""
    host = _host()
    if not host:
        return "로그인이 필요합니다. (심층 점검은 키움 현재가를 사용합니다)"
    names = manager.account_names()
    if not names:
        return "등록된 타사 계좌가 없습니다.\n" + USAGE

    def _build() -> str:
        from trading.report_format import SEP
        from trading.watch_real_depth import build_cross_account_risk, build_depth_brief

        blocks = [build_cross_account_risk(host=host).lines]
        for name in names:
            try:
                pf = calculate_external_portfolio(name, host)
            except ExternalAccountError as exc:
                blocks.append([f"[{name}] {exc}"])
                continue
            blocks.append(build_depth_brief(pf, host=host).lines)
        parts = []
        for b in blocks:
            if b:
                parts.append("\n".join(b))
        return (SEP + "\n").join(parts) if parts else "심층 점검 결과 없음"

    job = _placeholder_job("타사", f"타사 계좌 심층·교차 리스크 점검 중… ({len(names)}계좌)", _build, "심층 점검 실패")
    threading.Thread(target=job, name="watch-real-depth", daemon=True).start()
    return ""


def _depth_one(account_query: str) -> str:
    host = _host()
    if not host:
        return "로그인이 필요합니다. (심층 점검은 키움 현재가를 사용합니다)"
    try:
        account = _account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    count = len(manager.holdings(account))

    def _build() -> str:
        from trading.report_format import SEP
        from trading.watch_real_depth import format_depth_sections

        pf = calculate_external_portfolio(account, host)
        depth = format_depth_sections(pf, host=host)
        head = [
            f"[{account}] 심층 리스크 점검",
            f"* 기준: {pf.run_at:%m/%d %H:%M} · 평가손익 {round(pf.total_pnl):+,}원 ({pf.total_return_pct:+.2f}%)",
        ]
        body: list[str] = []
        for ln in depth:
            if ln == "":
                if body:
                    head += [SEP, *body]
                    body = []
            else:
                body.append(ln)
        if body:
            head += [SEP, *body]
        return "\n".join(head)

    job = _placeholder_job(account, f"[{account}] 심층·교차 리스크 점검 중… ({count}종목)", _build, "심층 점검 실패")
    threading.Thread(target=job, name="watch-real-depth", daemon=True).start()
    return ""


def _log_summary(account_query: str, days_raw: str) -> str:
    from trading.external_review_log import format_account_log

    account = _account_or_err(account_query)
    text = str(days_raw).strip().replace("일", "")
    if not text.isdigit():
        return f"일수는 숫자로 입력하세요. (입력: {days_raw})\n> 예: watch real {account} log · watch real {account} log 3"
    return format_account_log(account, days=int(text))


def _pulse_history(account_query: str, limit_raw: str) -> str:
    from trading.external_review_log import format_recent_pulses

    account = _account_or_err(account_query)
    text = str(limit_raw).strip().replace("건", "")
    if not text.isdigit():
        return f"건수는 숫자로 입력하세요. (입력: {limit_raw})\n> 예: watch real {account} pulse · watch real {account} pulse 5"
    return format_recent_pulses(account, limit=max(1, min(50, int(text))))


def _placeholder_job(account: str, placeholder: str, build: Callable[[], str], fail: str) -> Callable[[], None]:
    """임시 메시지를 보내고(message_id 확보) build() 결과로 그 메시지를 수정하는 작업. 임시 메시지 실패 시 새 메시지로 전송."""

    def _job() -> None:
        message_id = send_message_get_id(placeholder)

        def _deliver(text: str) -> None:
            # progress·훅이 비동기 큐로 보낸 메시지가 edit 보다 늦게 나가 리포트 중간에 끼지 않게 먼저 비움
            flush_outbound()
            if message_id:
                edit_message(message_id, text)
            else:
                send_message(text)

        try:
            _deliver(build())
        except ExternalAccountError as exc:
            _deliver(f"[ERR] {exc}")
        except Exception as exc:
            _deliver(f"[ERR] [{account}] {fail}: {exc}")

    return _job


def _evaluate(account_query: str, *, with_ai: bool = True) -> str:
    """계좌 정보 — 실시간 시세 → 잔고·손익·비중 + AI 계좌 종합 점검. 빈 문자열을 돌려줘 수신 루프가 따로 응답하지 않게 한다."""
    host = _host()
    if not host:
        return "로그인이 필요합니다. (현재가를 키움 시세로 조회합니다)"
    try:
        account = _account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    count = len(manager.holdings(account))

    def _build() -> str:
        from trading.watch_real_hooks import after_eval

        pf = calculate_external_portfolio(account, host)
        record_external_snapshot(pf)
        diagnosis = diagnose_portfolio(pf, host=host) if with_ai else None
        report = format_external_account_report(pf, diagnosis)
        after_eval(pf, diagnosis)
        return report

    work = "계좌 정보를 구성하고 AI 종합 점검을 수행 중입니다" if with_ai else "계좌 정보를 구성 중입니다"
    job = _placeholder_job(account, f"[{account}] 실시간 시세를 반영하여 {work}… ({count}종목)", _build, "실시간 평가 실패")
    threading.Thread(target=job, name="watch-real", daemon=True).start()
    return ""


def _analyze(account_query: str) -> str:
    """계좌 분석 — 실시간 시세 → 종목별 종합 점수(recmtotal) → 수익률 우선 대응 액션 → AI 매매 실행 지시.
    채점이 무거워(종목당 약 6초) 다른 분석과 같은 락을 쓴다."""
    host = _host()
    if not host:
        return "로그인이 필요합니다. (현재가·채점에 키움 시세를 씁니다)"
    try:
        account = _account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    count = len(manager.holdings(account))

    def _build() -> str:
        pf = calculate_external_portfolio(account, host)
        def _progress(msg: str) -> None:
            # 텔레그램으로는 보내지 않음 — send_message(비동기)와 edit_message(동기)가
            # 섞이면 최종 리포트 중간에 [watch] 진행 문구가 끼어 든다. 콘솔만 남김.
            print(f"[watch-real-anal] {msg}", flush=True)

        from trading.watch_real_hooks import after_anal

        analysis = analyze_external_account(pf, host, progress=_progress)
        analysis.diagnosis = diagnose_account(analysis)
        from trading.watch_real_gemini import enrich_watch_real_anal

        enrich_watch_real_anal(analysis, progress=_progress)
        report = format_external_analysis_report(analysis)
        after_anal(analysis)
        return report

    job = _placeholder_job(
        account,
        f"[{account}] 계좌 분석 중입니다… ({count}종목 · 약 {max(1, round(count * 6 / 60))}분)\n"
        "> 실시간 시세 -> 종목별 종합 점수(수급·차트·환경·재료) -> 수익률 우선 대응 액션 -> AI 매매 실행 지시",
        _build,
        "계좌 분석 실패",
    )
    return start_locked("watch-real-anal", job) or ""


def _list_text(account_query: str) -> str:
    try:
        account = _account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    rows = manager.holdings(account)
    if not rows:
        return f"[{account}] 등록된 보유 종목이 없습니다."
    cost = sum(h.cost for h in rows)
    lines = [f"[{account}] 등록 잔고 {len(rows)}종목 · 총 매입금액 {round(cost):,}원"]
    lines += [
        f"{idx}. {h.name or h.code} ({h.code}) - 수량 {h.qty:,} | 평단 {round(h.avg_price):,}"
        for idx, h in enumerate(rows, 1)
    ]
    lines.append(f"> 실시간 수익률: watch real {account}")
    return "\n".join(lines)


def _add(account_query: str, text: str) -> str:
    account = manager.find(account_query) or account_query
    try:
        lot = parse_lot_line(text)
    except ValueError as exc:
        return f"[ERR] {exc}"
    if lot is None:
        return USAGE
    found = _resolve(lot.code or lot.name)
    if isinstance(found, str):
        return found
    lot.code, lot.name = found
    before = next((h for h in manager.holdings(account) if h.code == lot.code), None)
    after = next(h for h in manager.add(account, [Lot(lot.name, lot.qty, lot.avg_price, lot.code)]) if h.code == lot.code)
    head = f"[OK] [{account}] {after.name} ({after.code}) 매수분 추가: {lot.qty:,}주 @ {round(lot.avg_price):,}"
    if before:
        return (
            f"{head}\n"
            f" - 병합: 수량 {before.qty:,} -> {after.qty:,} | 평단 {round(before.avg_price):,} -> {round(after.avg_price):,} (가중평균)"
        )
    return f"{head}\n - 신규 종목 · 계좌 {len(manager.holdings(account))}종목"


def _find_holding(account: str, query: str):
    rows = manager.holdings(account)
    q = query.strip()
    target = next((h for h in rows if q in (h.code, h.name)), None)
    if target is None:
        found = _resolve(q)
        if not isinstance(found, str):
            target = next((h for h in rows if h.code == found[0]), None)
    return target


def _set_holding(account_query: str, text: str) -> str:
    try:
        account = _account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    try:
        lot = parse_lot_line(text)
    except ValueError as exc:
        return f"[ERR] {exc}"
    if lot is None:
        return USAGE
    found = _resolve(lot.code or lot.name)
    if isinstance(found, str):
        return found
    lot.code, lot.name = found
    before = _find_holding(account, lot.code)
    if before is None:
        return f"[ERR] [{account}] 계좌에 없는 종목입니다 — 신규는 add 를 쓰세요: {_resolve_label(lot)}"
    if lot.qty <= 0:
        manager.remove(account, lot.code)
        return f"[OK] [{account}] {before.name} ({lot.code}) 수량 0 → 삭제 · 남은 {len(manager.holdings(account))}종목"
    after = manager.update_holding(account, lot.code, qty=lot.qty, avg_price=lot.avg_price, name=lot.name)
    assert after is not None
    return (
        f"[OK] [{account}] {after.name} ({after.code}) 보유 정정\n"
        f" - 수량 {before.qty:,} → {after.qty:,} | 평단 {round(before.avg_price):,} → {round(after.avg_price):,}"
    )


def _set_qty(account_query: str, text: str) -> str:
    from trading.external_account import parse_qty_line

    try:
        account = _account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    try:
        who, qty = parse_qty_line(text)
    except ValueError as exc:
        return f"[ERR] {exc}"
    found = _resolve(who)
    if isinstance(found, str):
        return found
    code, name = found
    before = _find_holding(account, code)
    if before is None:
        return f"[ERR] [{account}] 계좌에 없는 종목입니다: {who}"
    if qty <= 0:
        manager.remove(account, code)
        return f"[OK] [{account}] {before.name} ({code}) 수량 0 → 삭제 · 남은 {len(manager.holdings(account))}종목"
    after = manager.update_holding(account, code, qty=qty, name=name or before.name)
    assert after is not None
    return (
        f"[OK] [{account}] {after.name} ({after.code}) 수량 수정 (평단 {round(after.avg_price):,} 유지)\n"
        f" - 수량 {before.qty:,} → {after.qty:,}"
    )


def _resolve_label(lot: Lot) -> str:
    return f"{lot.name or lot.code} ({lot.code})" if lot.code else (lot.name or "?")


def _remove(account_query: str, query: str) -> str:
    try:
        account = _account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    target = _find_holding(account, query)
    if target is None or manager.remove(account, target.code) is None:
        return f"[ERR] [{account}] 계좌에 없는 종목입니다: {query}"
    return f"[OK] [{account}] {target.name} ({target.code}) 삭제 · 남은 {len(manager.holdings(account))}종목"


def _clear(account_query: str) -> str:
    try:
        account = _account_or_err(account_query)
    except ExternalAccountError as exc:
        return f"[ERR] {exc}"
    manager.delete_account(account)
    return f"[OK] [{account}] 계좌와 등록 잔고를 삭제했습니다."
