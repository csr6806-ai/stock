"""매일 오전 AI 시스템 점검 브리핑 — 매매 복기 고도화 제안 1건 + 개발·운영 개선 1건 + 바로 쓰는 개발 프롬프트.

  개발·운영 개선 유형: 버그 · 개발 효율 · 공통화 · 설정값 분리 (코드 수정 없이 settings.json 으로 바꾸게) 중 1가지
  실행: exit_scheduler 가 매일 settings daily_briefing.time(기본 10:45)에 run_daily_briefing() 호출
        (daily_briefing.weekends=false 면 평일만) · 수동은 '점검' 명령
  입력: 실행 시점에 실제 데이터로 채운 현황 — 복기 통계(최근 N일 청산·승률·근거 연결률), 추천 성과 기록 현황,
        데이터 파일별 행 수·크기, 이미 구현된 기능 목록, 최근 제안 이력(같은 주제 반복 방지),
        프로그램 변경 이력(utils/changelog.py → logs/changes/changelog.jsonl, 최근 N일 · 미기록 파일 변경),
        소스 정적 점검(utils/code_audit.py — 중복 함수·하드코딩 상수·광범위 except·TODO·큰 파일·설정 키),
        런타임 건강도(utils/runtime_health.py — ops 오류·문법 스모크·자동패치 실패)
  AI  : Gemini (utils.gemini.post_gemini_async, 모델 fallback · 한도 초과 SKIP) — CTO·수석 퀀트 역할, JSON 스키마 응답
  출력: 텔레그램 2개 메시지 (브리핑 본문 · 개발 프롬프트) — Design Language(이모지 없음) 평문
  자동 수정: daily_briefing.auto_fix=true 이고 (improve_type=버그 또는 runtime_health.needs_fix)이면
             elevate 패치 파이프라인으로 승인 없이 즉시 적용
  이력: logs/review/daily_briefing.jsonl (전체 JSON — 복기·다면 검토·개선·dev_prompt·근거·모델)
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from utils.gemini import GEMINI_MODEL_CANDIDATES, extract_text, is_quota_error, last_model_used, post_gemini_async

LOG = "[daily-briefing]"
_ROOT = Path(__file__).resolve().parent.parent
HISTORY_PATH = _ROOT / "logs" / "review" / "daily_briefing.jsonl"
DEV_PROMPT_MAX = 3500

IMPLEMENTED = """- 복기(복기 [일수], trading/trade_review.py): 체결 CSV FIFO 매수→매도 짝짓기 · 승률·손익비·Profit Factor · 진입 전략별 · 청산 사유별 · 베스트/워스트
- 장마감 청산 효율 MFE/MAE: auto_stop stage0부터 high/low_water 추적 · Pre-TP1(목표폭 80% 도달 시 손절폭 ½ 상향) · 복기 수익 포획률(실현/MFE) · TP1 직전 되돌림 손절 집계
- 주문 근거 기록(trading/trade_journal.py → logs/journal/order_journal.csv): register_order 마다 전략·사유 + 종합 점수와 구성 6항목(수급·차트·섹터·시황·유동성·재료) 개별 칸 · 수동 buy/sell 명령도 사유 기록
- 근거 연결: 종목코드·같은 날·체결 후 120초까지 허용(근거가 주문 응답 뒤에 남아 체결보다 늦을 수 있음) · 연결률(stats.trades.reason_linked)은 저널 도입 이후 주문만 분모 · [청산 사유별] 승률·평균 보유 비교
- 종목코드 조인: 체결 CSV 맨 끝 '종목코드' 열 · 복기는 코드 기준 FIFO·근거 연결 (예전 이름만 있는 행은 이름→코드 보완, 못 찾으면 Unknown)
- 복기 [1] 전략별 성과 분석: 진입 종합 점수 구간별(80+·60~79·60 미만) 승률·수익률·손익비 + 항목별 점수와 청산 수익률 상관계수(기여도)
- 복기 [11] 섹터 주도주/순환매: order_journal 섹터 점수 구간·대장주·Sector Decay · sector_map 업종 보정
- 주포 판정 고도화(trading/smart_money_tracker.py): 진성 기관(기관계 − 금융투자×0.5, 금융투자 비중 50%↑인 날) · 순매수일 VWAP 평단가(60일 → 20일 → 금액÷수량 순 대체) · 20일 모멘텀 주포 이탈·교체(20일 순매도 ≥ 60일 누적 30% → 지지선 가산 ×0.5) · 주포 점수 -25~+22
- 판단 이력(signal_log action·note): auto buy·watch buy 채점 전 종목의 매수 주문/스킵(점수 미달·필터·예산·악재)/실패, auto sell·watch sell 보유 종목의 매도 대상/스킵/보류 → 복기 [3] 사후 검증·놓친 상승/하락 TOP 3
- watch real 스냅샷(real_eval: 계좌·수익률·비중, 하루 1회) → 복기 [4] 타사 계좌 추이
- signal_log·recm_log 수익률 갱신: pandas 메모리 계산 → 최신 파일 병합 → 임시 파일 replace 1회 (signal_log 신규 기록은 append)
- 최신 추천 성과 추적(trading/signal_log.py → logs/review/signal_log.csv): recmtotal·auto buy·watch·타사 계좌 분석의 종합 점수/대응 액션 5·10·20거래일 수익률, 평일 16:10 자동 갱신
- 종합 점수 = 수급55·차트25·섹터5·시황5·유동성5·재료5 (trading/total_score.py, setweight 로 무중단 변경 · trading/weight_config.py)
- 타사 계좌(watch real / watch real anal): 수익률 우선 대응 액션(trading/position_action.py) + AI 매매 지시(trading/portfolio_advisor.py)
- 안전장치(trading/safety_guard.py) · 포트폴리오 리스크(trading/portfolio_risk.py) · 승인 전 AI 전문가 검토(trading/expert_review.py)
- 체결 CSV 장마감·log sync 는 ka10076 기준 재작성(.bak 보관), 주말에는 동기화하지 않음
- 추천 채점 파라미터: config/data/scoring_params.json + 텔레그램 params 명령(trading/recm_scoring.py 상수 외부화)
- 진입 유동성·페이스(entry_guard, settings.json): 개인투자 프로필(억 단위·burst·book_depth 등) 적용
- watch real set/qty: 타사 계좌 보유 수량·평단 수동 보정(config/data/external_accounts.json)
- 복기 [3] 스킵·놓친 상승/하락 TOP · [5] 진입 지연(체결까지 초) 분석
- 데일리 브리핑 이력 logs/review/daily_briefing.jsonl v2(다면 검토·dev_prompt 전부 저장)
- 프로그램 변경 이력: utils/changelog.py · 텔레그램 변경이력 · 시작 시 미기록 소스 자동 감지
- 텔레그램 공통: utils/helpers.py login_host · format_ratio_pct (명령 모듈 중복 제거)
- 손절 대응: 손절 놓침·전량 정리 구간([놓침청산], trading/position_action.py)"""

ARCHITECTURE = """- 저장소: 전부 CSV/JSON 파일 (DB 없음). 체결 logs/YYYYMMDD_{paper|real}.csv(일별 파일, 종목코드 없이 종목명만) ·
  주문 근거 logs/journal/order_journal.csv · 추천 성과 logs/review/signal_log.csv · recm 성과 logs/recm/recm_log.csv ·
  패닉 판정 logs/panic/panic_review.csv · 런타임 설정·상태 config/data/*.json (settings, auto_stops, fractional_state, external_accounts, watchlist)
- 쓰기: 모듈마다 threading.Lock + 임시 파일 → replace (파일 단위). 수익률 갱신은 읽기 1회·쓰기 1회지만 여전히 파일 전체 재작성
- 동시성: 텔레그램 수신 스레드 + 기능별 백그라운드 스레드(작업마다 asyncio.run) + holdings_watch(장중 10초 잔고 diff → 체결 행 추가) + auto_stop(3초)
- 체결 가격: 잔고 diff 감지 시점 현재가로 먼저 기록 → 장마감/log sync 때 ka10076 체결가로 다시 씀 (재시작 중 체결은 sync 전까지 누락)
- 파일 간 키: 종목코드 (체결 CSV 는 종목코드 열 도입 전 과거 행만 종목명 → 이름 보완·Unknown 처리)"""

IMPROVE_TYPES = ("버그", "개발 효율", "공통화", "설정값 분리")

SYSTEM_PROMPT = """당신은 ai-stock 프로젝트(키움 REST 자동매매 + 텔레그램 봇, Python)의 CTO 이자 15년 차 수석 퀀트 트레이더입니다.
지금은 오전 브리핑 시간입니다 (주말에는 장이 없으니 지난 주 매매를 돌아보는 관점으로). 사용자 메시지의 JSON(구현 현황 · 아키텍처 · 실제 데이터 통계 ·
소스 정적 점검 code_facts · 런타임 건강도 runtime_health · 최근 제안 이력 · 프로그램 변경 이력 recent_code_changes · 미기록 변경 pending_code_changes)을 근거로
오늘 1가지 [매매 복기 고도화] 과제와 1가지 [개발·운영 개선] 과제를 도출하고, 바로 개발에 쓸 프롬프트를 작성하세요.

규칙:
- implemented 에 이미 있는 기능을 다시 제안하지 말고, 그 위에 쌓는 다음 단계를 제안한다.
- recent_code_changes 의 title·summary·details·files 에 이미 반영된 개발 과제는 improve·dev_prompt 에서 다시 구현하지 말고, 후속·검증·확장만 제안한다.
- pending_code_changes 가 있으면 dev_prompt 에 '먼저 변경이력 기록 확인'보다 구체적 후속 과제를 제안한다 (단순 반복 금지).
- recent_proposals 의 주제와 겹치지 않게 한다 (같은 문제면 다른 각도·다음 단계로).
- avoid_history(점검·고도화 제안·고도화 개발·changelog) 에 이미 있는 주제는 반복하지 않는다. 후속만 허용.
- **우선순위(최상):** runtime_health.needs_fix 이 true 이거나 recent_ops_errors / compile_errors 가 있으면
  improve_type 은 반드시 "버그" 로 두고, 해당 오류 메시지·출처(source)·파일 경로를 근거로
  기존에 동작하던 기능이 깨진 회귀 또는 런타임 예외를 고치는 improve·dev_prompt 를 작성한다.
  (예: float(NAType), TypeError, 자동매수 실패, 문법 오류 모듈)
- stats 의 숫자(승률·근거 연결률·기록 건수·제외 행 수 등)를 근거로 왜 오늘 이 과제가 가장 시급한지 짚는다. 데이터에 없는 사실을 지어내지 않는다.
- stats.trades.records_since 이전 매매에는 근거·성과 기록이 없는 것이 정상이다 (도입 직후 근거 연결 0건·추천 기록 0건은 결함이 아니다).
- 복기 과제는 세 관점으로 검토: developer(구현 효율·데이터 정합성), trader(매매 엣지 발굴·심리 통제), ai_expert(향후 ML/LLM 학습 데이터 가치). 각 200자 이내.
- 개발·운영 개선 과제는 대규모 구조 변경(DB 전환·프레임워크 교체 등)이 아니라 한 번의 개발 세션으로 끝낼 수 있는 실용 과제 1가지.
  improve_type 은 다음 중 하나: 버그(오류가 숨거나 잘못 동작할 수 있는 곳) · 개발 효율(중복·복잡도·테스트 공백 정리) ·
  공통화(여러 파일의 같은 함수·로직을 utils/ 등 한 곳으로) · 설정값 분리(코드에 박힌 기준값을 config/data/settings.json 으로 빼서 재시작·코드 수정 없이 변경).
  반드시 code_facts 또는 runtime_health 의 실제 항목을 근거로 파일 경로·함수/상수 이름을 improve_target 에 적는다.
  설정값 분리는 settings_keys 에 이미 있는 키를 다시 제안하지 않는다.
  improve_problem·improve_solution 각 250자 이내, improve_target 150자 이내.
- dev_prompt: 두 과제를 통합해 Cursor/자동패치 에 그대로 붙여넣을 개발 지시문. 수정·추가할 파일 경로, 클래스/함수 이름, 데이터 스키마 또는 로직 흐름,
  테스트(tests/ unittest), 프로젝트 규칙(키움 호출은 api/, 매매 로직은 trading/, 명령은 telegram/commands/, 공통은 utils/, 런타임 설정은 config/data/settings.json,
  텔레그램 출력은 이모지 없이 [1]·*·-·> 와 ==================== 구분선)을 포함한다. 3,000자 이내.
- 한국어, 이모지 없이. 반드시 JSON 객체 하나로만 답한다."""

_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "review_topic": {"type": "STRING"},
        "developer": {"type": "STRING"},
        "trader": {"type": "STRING"},
        "ai_expert": {"type": "STRING"},
        "improve_type": {"type": "STRING", "enum": list(IMPROVE_TYPES)},
        "improve_target": {"type": "STRING"},
        "improve_problem": {"type": "STRING"},
        "improve_solution": {"type": "STRING"},
        "dev_prompt": {"type": "STRING"},
    },
    "required": [
        "review_topic", "developer", "trader", "ai_expert",
        "improve_type", "improve_target", "improve_problem", "improve_solution", "dev_prompt",
    ],
}


@dataclass
class Briefing:
    data: dict = field(default_factory=dict)
    skipped: str = ""
    model: str = ""
    evidence: str = ""  # 리포트 하단 근거 한 줄
    auto_fix_note: str = ""  # auto_fix 기동·보류 안내


# ---------------------------------------------------------------------------
# 현황 수집 (실제 데이터)
# ---------------------------------------------------------------------------


def _csv_rows(path: Path) -> int:
    try:
        with path.open(encoding="utf-8-sig") as f:
            return max(0, sum(1 for line in f if line.strip() and not line.startswith("#")) - 1)
    except OSError:
        return 0


def _store_stats() -> dict:
    logs = _ROOT / "logs"
    trade_files = sorted(logs.glob("2*_*.csv"))
    stores = {
        "trade_csv_files": len(trade_files),
        "trade_csv_rows": sum(_csv_rows(p) for p in trade_files),
        "trade_csv_bak_files": len(list(logs.glob("2*_*.csv.bak"))),
    }
    for key, rel in (
        ("order_journal_rows", "logs/journal/order_journal.csv"),
        ("signal_log_rows", "logs/review/signal_log.csv"),
        ("recm_log_rows", "logs/recm/recm_log.csv"),
        ("panic_review_rows", "logs/panic/panic_review.csv"),
    ):
        stores[key] = _csv_rows(_ROOT / rel)
    data_dir = _ROOT / "config" / "data"
    stores["config_json"] = {p.name: p.stat().st_size for p in sorted(data_dir.glob("*.json"))}
    return stores


def collect_context(
    review_days: int,
    history_days: int,
    *,
    changelog_days: int = 30,
    changelog_max: int = 15,
) -> tuple[dict, str]:
    """(LLM 입력 dict, 리포트 하단 근거 한 줄)."""
    from trading.signal_log import load_signals
    from trading.trade_review import journal_coverage, review_trades, trip_stats

    review = review_trades(review_days)
    s = trip_stats(review.trips)
    cov = journal_coverage(review)
    linked = f"{cov.linked_trips}/{cov.eligible_trips}"
    trades = {
        "days": review_days,
        "mode": review.mode_tag,
        "closed_trips": len(review.trips),
        "open_positions": len(review.open_names),
        "unmatched_sells": review.unmatched_sells,
        "bad_rows": review.bad_rows,
        "weekend_duplicate_rows": review.weekend_rows,
        "reason_linked": linked,  # 저널 도입 이후 주문이 있는 청산 건 기준
        "reason_linked_detail": {
            "entry": f"{cov.entry_linked}/{cov.entry_eligible}",
            "exit": f"{cov.exit_linked}/{cov.exit_eligible}",
            "pre_journal_trips": cov.pre_journal_trips,
        },
    }
    if s:
        trades.update(
            win_rate=round(s.win_rate, 1), total_pnl=round(s.total_pnl), avg_pct=round(s.avg_pct, 2),
            payoff=round(s.payoff, 2) if s.payoff else None,
            profit_factor=round(s.profit_factor, 2) if s.profit_factor else None,
            avg_hold_days=round(s.avg_hold_days, 1),
        )
        by_strategy: dict[str, int] = {}
        for t in review.trips:
            by_strategy[t.entry_strategy] = by_strategy.get(t.entry_strategy, 0) + 1
        trades["entry_strategies"] = by_strategy
        trades["exit_categories"] = sorted({t.exit_category for t in review.trips})
    from trading.trade_journal import load_journal

    journal = load_journal()
    signals = load_signals()
    trades["records_since"] = {
        "order_journal": journal[0]["일시"][:10] if journal else "아직 기록 없음 (이번 버전부터 기록 시작)",
        "signal_log": f"{signals[0]['date'][:4]}-{signals[0]['date'][4:6]}-{signals[0]['date'][6:]}" if signals
        else "아직 기록 없음 (이번 버전부터 기록 시작)",
    }
    by_source: dict[str, int] = {}
    for r in signals:
        by_source[r.get("source", "")] = by_source.get(r.get("source", ""), 0) + 1
    signal_stats = {"rows": len(signals), "by_source": by_source, "ret5_filled": sum(1 for r in signals if r.get("ret5"))}
    from utils import changelog
    from utils.code_audit import collect_code_facts
    from utils.runtime_health import collect_runtime_health

    recent_code_changes = changelog.briefing_entries(days=changelog_days, max_entries=changelog_max)
    pending_code_changes = changelog.pending_changes_summary()
    from utils.elevate_history import collect_avoid_history, evidence_suffix

    avoid_history = collect_avoid_history(
        history_days=max(history_days, 30),
        changelog_days=changelog_days,
        changelog_max=max(changelog_max, 25),
    )
    runtime_health = collect_runtime_health(days=3, max_events=30)
    def _isolated(label: str, loader):
        try:
            return loader()
        except Exception as exc:
            print(f"{LOG} {label} summary skipped: {exc}", flush=True)
            return {}

    def _trailing_summary():
        from trading.trade_review import summarize_trailing_outcomes

        raw = summarize_trailing_outcomes(days=review_days)
        return {
            "count": raw.get("count"),
            "avg_mfe_pct": raw.get("avg_mfe_pct"),
            "avg_mae_pct": raw.get("avg_mae_pct"),
            "avg_giveback_pct": raw.get("avg_giveback_pct"),
            "avg_capture_ratio": raw.get("avg_capture_ratio"),
            "sample_ok": raw.get("sample_ok"),
            "by_regime": raw.get("by_regime") or {},
        }

    def _mfe_summary():
        from trading.trade_review import attach_mfe_mae, mfe_mae_stats

        attach_mfe_mae(review)
        stats = mfe_mae_stats(review.trips)
        if stats is None:
            return {"n": 0}
        return {
            "n": stats.n,
            "avg_capture_pct": stats.avg_capture_pct,
            "pre_tp1_giveback": stats.pre_tp1_giveback,
        }

    def _skip_summary():
        from datetime import timedelta as _td

        from trading.trade_review import summarize_buy_skip_outcomes

        end = date.today()
        start = end - _td(days=max(1, int(review_days)))
        rows = summarize_buy_skip_outcomes(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))
        top = sorted(rows, key=lambda item: item.n, reverse=True)[:5]
        return [
            {
                "reason_code": item.reason_code,
                "n": item.n,
                "avg_ret_1d": item.avg_ret_1d,
                "avg_ret_3d": item.avg_ret_3d,
                "avg_ret_5d": item.avg_ret_5d,
            }
            for item in top
        ]

    def _followup_summary():
        from trading.trade_review import summarize_buy_followup_outcomes

        raw = summarize_buy_followup_outcomes(days=review_days)
        by_state: dict[str, int] = {}
        drifts = []
        for row in raw.get("records") or []:
            state = str(row.get("market_state") or "").strip()
            if state:
                by_state[state] = by_state.get(state, 0) + 1
            try:
                if row.get("drift_pct_vs_anchor") is not None:
                    drifts.append(float(row["drift_pct_vs_anchor"]))
            except (TypeError, ValueError):
                pass
        return {
            "total": raw.get("total"),
            "amended": raw.get("amended"),
            "cancelled": raw.get("cancelled"),
            "filled": raw.get("filled"),
            "avg_chase_pct": raw.get("avg_chase_pct"),
            "by_market_state": by_state,
            "avg_drift_pct_vs_anchor": round(sum(drifts) / len(drifts), 2) if drifts else None,
        }

    def _deferred_summary():
        from trading.trade_review import summarize_deferred_sell_outcomes

        raw = summarize_deferred_sell_outcomes(days=review_days)
        compact = {k: v for k, v in raw.items() if k != "records"}
        return compact

    context = {
        "today": f"{date.today():%Y-%m-%d (%a)}",
        "implemented": IMPLEMENTED,
        "architecture": ARCHITECTURE,
        "stats": {"trades": trades, "signals": signal_stats, "stores": _store_stats()},
        "code_facts": collect_code_facts(),
        "runtime_health": runtime_health,
        "recent_proposals": recent_history(history_days),
        "recent_code_changes": recent_code_changes,
        "pending_code_changes": pending_code_changes,
        "avoid_history": avoid_history,
        "trailing_summary": _isolated("trailing", _trailing_summary),
        "mfe_mae_summary": _isolated("mfe_mae", _mfe_summary),
        "buy_skip_summary": _isolated("buy_skip", _skip_summary),
        "followup_summary": _isolated("followup", _followup_summary),
        "deferred_sell_summary": _isolated("deferred_sell", _deferred_summary),
    }
    evidence = (
        f"최근 {review_days}일 청산 {len(review.trips)}건"
        + (f" · 승률 {s.win_rate:.1f}%" if s else "")
        + f" · 근거 연결 {linked}(저널 도입 이전 {cov.pre_journal_trips}건 제외)"
        + f" · 추천 기록 {len(signals)}건(5일 확정 {signal_stats['ret5_filled']})"
        + f" · 개발 반영 이력 {len(recent_code_changes)}건"
        + (f"(미기록 변경 {pending_code_changes['count']}파일)" if pending_code_changes.get("count") else "")
        + f" · 진단 {runtime_health.get('severity', 'ok')}: {runtime_health.get('summary', '')}"
    )
    if recent_code_changes:
        tail = recent_code_changes[-3:]
        evidence += " · 최근 #" + " · #".join(f"{r['id']} {r['title'][:24]}" for r in tail)
    evidence += evidence_suffix(avoid_history)
    return context, evidence


def recent_history(days: int) -> list[dict]:
    if not HISTORY_PATH.is_file():
        return []
    since = f"{date.today() - timedelta(days=days):%Y-%m-%d}"
    out = []
    for line in HISTORY_PATH.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(row.get("date", "")) >= since:
            out.append({
                "date": row.get("date", ""),
                "review_topic": row.get("review_topic", ""),
                "improve_type": row.get("improve_type", "구조 개선"),
                "improve_solution": row.get("improve_solution") or row.get("arch_solution", ""),
            })
    return out[-days:]


_HISTORY_FIELDS = tuple(_RESPONSE_SCHEMA["required"])


def _save_history(b: Briefing) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    row = {
        "version": 2,
        "date": f"{now:%Y-%m-%d}",
        "generated_at": now.isoformat(timespec="seconds"),
        "model": b.model,
        "evidence": b.evidence,
        **{k: str(b.data.get(k) or "").strip() for k in _HISTORY_FIELDS},
    }
    with HISTORY_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# AI 호출 · 출력
# ---------------------------------------------------------------------------


async def _ask(context: dict, *, timeout: float, thinking_level: str) -> Briefing:
    config: dict = {"temperature": 0.5, "responseMimeType": "application/json", "responseSchema": _RESPONSE_SCHEMA}
    if thinking_level:
        config["thinkingConfig"] = {"thinkingLevel": thinking_level}
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": json.dumps(context, ensure_ascii=False)}]}],
        "generationConfig": config,
    }
    payload, error = await post_gemini_async(body, log_tag="daily-briefing", timeout=timeout, rounds=1)
    if error:
        return Briefing(skipped=error if is_quota_error(error) else f"AI 호출 실패 ({error[:80]})")
    text, error = extract_text(payload or {})
    if error:
        return Briefing(skipped=f"AI 응답 오류 ({error[:80]})")
    try:
        data = json.loads(text or "{}")
    except json.JSONDecodeError as exc:
        return Briefing(skipped=f"AI 응답 JSON 파싱 실패 ({exc})")
    missing = [k for k in _RESPONSE_SCHEMA["required"] if not str(data.get(k) or "").strip()]
    if missing:
        return Briefing(skipped=f"AI 응답 항목 누락 {missing}")
    return Briefing({k: str(data[k]).strip() for k in _RESPONSE_SCHEMA["required"]}, model=last_model_used() or "")


def generate_briefing(cfg: dict | None = None) -> Briefing:
    """현황 수집 → Gemini → Briefing. 예외를 던지지 않는다 (실패는 skipped)."""
    from utils.settings import get_daily_briefing

    cfg = cfg or get_daily_briefing()
    per_model = float(cfg.get("timeout_sec", 90))
    total = max(float(cfg.get("total_timeout_sec", 240)), per_model)
    thinking = str(cfg.get("thinking_level") or "")
    try:
        context, evidence = collect_context(
            int(cfg.get("review_days", 30)),
            int(cfg.get("history_days", 14)),
            changelog_days=int(cfg.get("changelog_days", 30)),
            changelog_max=int(cfg.get("changelog_max_entries", 15)),
        )
    except Exception as exc:
        return Briefing(skipped=f"현황 수집 실패 ({exc})")
    facts = context["code_facts"]
    print(
        f"{LOG} 시작 — 입력 JSON {len(json.dumps(context, ensure_ascii=False)):,}자"
        f" · 최근 제안 {len(context['recent_proposals'])}건 · 변경 이력 {len(context['recent_code_changes'])}건"
        f" · 소스 점검 {facts['scanned_files']}파일(중복 함수 {len(facts['duplicate_helpers'])} · 하드코딩 상수 파일 {len(facts['hardcoded_constants'])})"
        f" · 모델 순서 {' → '.join(GEMINI_MODEL_CANDIDATES)} · 모델당 {per_model:g}초 · 전체 {total:g}초 · 추론 {thinking or '기본'}",
        flush=True,
    )
    started = time.monotonic()
    try:
        b = asyncio.run(asyncio.wait_for(_ask(context, timeout=per_model, thinking_level=thinking), total))
    except asyncio.TimeoutError:
        b = Briefing(skipped=f"AI 응답 시간 초과(전체 {total:g}초)")
    except Exception as exc:
        b = Briefing(skipped=f"AI 오류 ({exc})"[:120])
    b.evidence = evidence
    elapsed = time.monotonic() - started
    print(f"{LOG} " + (f"SKIP {b.skipped}" if b.skipped else f"완료 · 모델 {b.model}") + f" · {elapsed:.1f}초", flush=True)
    return b


def format_briefing(b: Briefing, now: datetime | None = None) -> list[str]:
    """[브리핑 본문, 개발 프롬프트] 텔레그램 평문 메시지 목록."""
    from trading.report_format import SEP, section_title

    now = now or datetime.now()
    head = section_title(1, f"AI-Stock 데일리 시스템 브리핑 ({now:%m/%d %H:%M})")
    defer_lines: list[str] = []
    followup_lines: list[str] = []
    trailing_lines: list[str] = []
    try:
        from utils.settings import get_trade_review_settings

        review_cfg = get_trade_review_settings()
        follow_days = max(1, int(review_cfg.get("briefing_followup_days", 3)))
    except Exception:
        follow_days = 3
        review_cfg = {}
    try:
        from trading.trade_review import (
            format_deferred_sell_review_block,
            format_followup_review_block,
            format_trailing_review_block,
            summarize_trailing_outcomes,
        )

        defer_lines = format_deferred_sell_review_block(days=follow_days)
        followup_lines = format_followup_review_block(days=follow_days)
        trail_days = max(1, int(review_cfg.get("trailing_review_days", 14) or 14))
        min_samples = int(review_cfg.get("min_review_samples", 5) or 5)
        trailing_summary = summarize_trailing_outcomes(days=trail_days)
        if int(trailing_summary.get("count") or 0) > 0:
            trailing_lines = format_trailing_review_block(trailing_summary, min_samples=min_samples)
    except Exception as exc:
        print(f"{LOG} deferred/followup review: {exc}", flush=True)
    review_extra = (
        *(defer_lines + [SEP] if defer_lines else []),
        *(followup_lines + [SEP] if followup_lines else []),
        *(trailing_lines + [SEP] if trailing_lines else []),
    )
    if b.skipped:
        skip_parts = [*head]
        if review_extra:
            skip_parts += list(review_extra)
        skip_parts += [f"* SKIP — {b.skipped}", f"> {b.evidence}" if b.evidence else "> 현황 수집 전 실패"]
        return ["\n".join(skip_parts)]
    d = b.data
    body = [
        *head,
        *review_extra,
        "[매매 복기 고도화 제안]",
        f"* 주제: {d['review_topic']}",
        "* 다면 검토",
        f" - 개발자: {d['developer']}",
        f" - 트레이더: {d['trader']}",
        f" - AI 전문가: {d['ai_expert']}",
        SEP,
        "[개발·운영 개선 제안] (버그 · 개발 효율 · 공통화 · 설정값 분리)",
        f"* 유형: {d['improve_type']}",
        f"* 대상: {d['improve_target']}",
        f"* 문제점: {d['improve_problem']}",
        f"* 해결책: {d['improve_solution']}",
        SEP,
        f"> 근거: {b.evidence}",
        f"> AI 제안 ({b.model}) · 개발 프롬프트는 다음 메시지",
    ]
    prompt = d["dev_prompt"]
    if len(prompt) > DEV_PROMPT_MAX:
        prompt = prompt[: DEV_PROMPT_MAX - 20].rstrip() + "\n...(길이 제한으로 생략)"
    auto_note = ""
    if getattr(b, "auto_fix_note", ""):
        auto_note = f"\n> {b.auto_fix_note}"
    dev = [
        "[즉시 적용 개발 프롬프트] (복사해서 Cursor 에 입력 · auto_fix 시 자동 패치)",
        "```text",
        prompt,
        "```" + auto_note,
    ]
    return ["\n".join(body), "\n".join(dev)]


def should_auto_fix(b: Briefing, cfg: dict | None = None, health: dict | None = None) -> bool:
    """버그 제안 또는 런타임 오류 진단 시 자동 패치 여부."""
    from utils.settings import get_daily_briefing

    cfg = cfg or get_daily_briefing()
    if not cfg.get("auto_fix", False) or b.skipped or not b.data:
        return False
    improve = str(b.data.get("improve_type") or "").strip()
    if improve == "버그":
        return True
    if health and health.get("needs_fix"):
        return True
    return False


def maybe_auto_fix_from_briefing(b: Briefing, *, health: dict | None = None) -> str:
    """브리핑 결과로 elevate 패치를 승인 없이 기동. 안내 문구 또는 빈 문자열."""
    from utils.settings import get_daily_briefing, get_elevate_cycle

    cfg = get_daily_briefing()
    if not should_auto_fix(b, cfg, health):
        return ""
    from utils.elevate_state import get_pending, load_state, set_pending

    state = load_state()
    if state.get("running"):
        return "자동 수정 보류 — 고도화 개발이 이미 실행 중"
    if get_pending():
        return "자동 수정 보류 — 승인 대기 제안이 있어 충돌 방지"

    d = b.data
    title = str(d.get("improve_target") or d.get("review_topic") or "시스템 브리핑 자동 수정")[:80]
    summary = str(d.get("improve_problem") or "")[:240]
    outline = (
        f"[브리핑 자동 수정]\n"
        f"유형: {d.get('improve_type')}\n"
        f"대상: {d.get('improve_target')}\n"
        f"문제: {d.get('improve_problem')}\n"
        f"해결: {d.get('improve_solution')}\n\n"
        f"{d.get('dev_prompt') or ''}"
    )
    slot = f"briefing-{datetime.now():%Y%m%d-%H%M}"
    proposal = set_pending(
        lane="system",
        slot=slot,
        title=title,
        summary=summary,
        outline=outline[:8000],
        evidence=b.evidence or "",
        expert={"source": "daily_briefing_auto_fix", "severity": (health or {}).get("severity", "")},
        lane_mode="system",
    )
    try:
        from utils.elevate_history import record_proposal

        record_proposal(
            lane="system",
            title=title,
            summary=summary,
            outline=outline[:2000],
            status="auto_approved",
            slot=slot,
            expert=proposal.get("expert") if isinstance(proposal.get("expert"), dict) else {},
        )
    except Exception as exc:
        print(f"{LOG} record_proposal: {exc}", flush=True)

    from telegram.elevate_implementer import start_implementation_thread

    elev_cfg = get_elevate_cycle()
    # 브리핑 전용 타임아웃·파일 수 (elevate 설정 재사용)
    if not start_implementation_thread(elev_cfg):
        return "자동 수정 기동 실패 — pending 없음"
    return f"오류·회귀 진단 → 개발 프롬프트 자동 적용 시작 ({title[:40]})"


def run_daily_briefing() -> Briefing:
    """생성 → 텔레그램 전송 → 이력 저장 → (옵션) 자동 패치 (스케줄러·'점검' 명령 공용)."""
    from telegram.tel_send import send_message
    from utils.runtime_health import collect_runtime_health
    from utils.settings import get_daily_briefing

    b = generate_briefing()
    health = None
    try:
        health = collect_runtime_health(days=3, max_events=30)
    except Exception as exc:
        print(f"{LOG} runtime_health: {exc}", flush=True)

    note = ""
    if not b.skipped:
        try:
            note = maybe_auto_fix_from_briefing(b, health=health)
        except Exception as exc:
            note = f"자동 수정 오류: {exc}"[:120]
            print(f"{LOG} auto_fix: {exc}", flush=True)
    if note:
        b.auto_fix_note = note

    for text in format_briefing(b):
        send_message(text)
    if note and not b.skipped:
        send_message(f"[시스템 브리핑 자동 수정] {note}")
    if not b.skipped:
        _save_history(b)
    return b
