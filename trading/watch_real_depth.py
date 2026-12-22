"""타사 계좌(watch real) 심층 검토 WR21~WR23 — 실제 보유 기반 기계적 리스크.

  WR21 depth brief : 섹터 쏠림 · 고점 반납 · 당일 PnL 델타 · 보유일수/정체 · 직전 anal 액션
  WR22 AI payload  : portfolio_payload 보강용 dict (동일 근거를 Gemini 진단에 전달)
  WR23 cross-account: 한투·삼증 등 전 타사 계좌 합산 동일종목·섹터 집중

주문 없음. eval/anal 리포트·AI 진단 입력에만 사용.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

LOG = "[watch-real-depth]"


@dataclass
class DepthBrief:
    """단일 계좌 심층 리스크 (기계적)."""

    lines: list[str] = field(default_factory=list)
    sector_weights: dict[str, float] = field(default_factory=dict)
    peak_drawdowns: list[dict] = field(default_factory=list)
    morning_deltas: list[dict] = field(default_factory=list)
    stagnant: list[dict] = field(default_factory=list)
    prior_actions: list[dict] = field(default_factory=list)
    payload: dict = field(default_factory=dict)


@dataclass
class CrossAccountRisk:
    """교차계좌 집중·중복."""

    lines: list[str] = field(default_factory=list)
    duplicates: list[dict] = field(default_factory=list)
    sector_weights: dict[str, float] = field(default_factory=dict)
    payload: dict = field(default_factory=dict)


def _cfg() -> dict:
    try:
        from utils.settings import get_portfolio_advisor

        return get_portfolio_advisor()
    except Exception:
        return {}


def _sector_of(code: str, host: str | None = None) -> str:
    try:
        from utils.stock_lookup import lookup_stock_meta

        return str(lookup_stock_meta(code, host=host).get("sector") or "") or "미분류"
    except Exception:
        return "미분류"


def _morning_pnl_by_code(account: str) -> dict[str, float]:
    """당일 첫 스냅샷의 종목별 pnl_pct (없으면 빈 dict)."""
    try:
        from trading.external_review_log import read_snapshots

        day = datetime.now().strftime("%Y-%m-%d")
        rows = [r for r in read_snapshots(days=1, account=account) if str(r.get("date") or "")[:10] == day]
    except Exception:
        return {}
    if not rows:
        return {}
    # 가장 이른 hhmm 묶음
    first_hhmm = min(str(r.get("hhmm") or "99:99") for r in rows)
    out: dict[str, float] = {}
    for r in sorted(rows, key=lambda x: str(x.get("ts") or "")):
        if str(r.get("hhmm") or "") != first_hhmm:
            continue
        code = str(r.get("code") or "")
        if not code:
            continue
        try:
            out[code] = float(r.get("pnl_pct"))
        except (TypeError, ValueError):
            continue
    return out


def build_depth_brief(pf, *, host: str | None = None) -> DepthBrief:
    """WR21: eval/anal 공통 — 실제 보유 기계적 심층 브리프."""
    cfg = _cfg()
    if not bool(cfg.get("depth_brief", True)):
        return DepthBrief()
    sector_thr = float(cfg.get("depth_sector_pct", 50) or 50)
    peak_thr = float(cfg.get("depth_peak_drawdown_pct", 3.0) or 3.0)
    name_conc = float(cfg.get("concentration_pct", 20) or 20)

    brief = DepthBrief()
    if not getattr(pf, "evaluated", None):
        return brief

    # --- 섹터 비중 ---
    sector_w: dict[str, float] = defaultdict(float)
    sector_names: dict[str, list[str]] = defaultdict(list)
    for p in pf.evaluated:
        sec = _sector_of(p.holding.code, host)
        w = float(pf.weight_pct(p))
        sector_w[sec] += w
        sector_names[sec].append(p.holding.name or p.holding.code)
    brief.sector_weights = {k: round(v, 2) for k, v in sorted(sector_w.items(), key=lambda x: -x[1])}

    # --- state: peak · prior action · ignore ---
    try:
        from trading.external_watch_state import get_account_state

        state = get_account_state(pf.account)
    except Exception:
        state = {}
    morning = _morning_pnl_by_code(pf.account)

    try:
        from trading.external_account import holding_days
        from utils.settings import get_position_action

        pacfg = get_position_action()
        stagnant_days = max(1, int(pacfg.get("stagnant_days", 5)))
        stagnant_max = float(pacfg.get("stagnant_max_return_pct", 1.0))
    except Exception:
        holding_days = None  # type: ignore
        stagnant_days, stagnant_max = 5, 1.0

    for p in pf.evaluated:
        h = p.holding
        code = h.code
        name = h.name or code
        w = float(pf.weight_pct(p))
        ret = float(p.return_pct)
        old = state.get(code) or {}

        # 고점 반납
        try:
            peak = float(old["peak_pnl_pct"]) if old.get("peak_pnl_pct") is not None else ret
        except (TypeError, ValueError):
            peak = ret
        peak = max(peak, ret)
        drawdown = round(peak - ret, 2)
        if peak >= peak_thr and drawdown >= peak_thr:
            brief.peak_drawdowns.append(
                {"code": code, "name": name, "peak": peak, "now": round(ret, 2), "drawdown": drawdown, "weight": round(w, 2)}
            )

        # 당일 델타
        if code in morning:
            delta = round(ret - morning[code], 2)
            if abs(delta) >= 1.0:
                brief.morning_deltas.append(
                    {
                        "code": code,
                        "name": name,
                        "morning": round(morning[code], 2),
                        "now": round(ret, 2),
                        "delta": delta,
                        "weight": round(w, 2),
                    }
                )

        # 정체 후보
        days = None
        if holding_days is not None:
            try:
                days = holding_days(h)
            except Exception:
                days = None
        if days is not None and days >= stagnant_days and ret <= stagnant_max:
            brief.stagnant.append(
                {"code": code, "name": name, "days": days, "return_pct": round(ret, 2), "weight": round(w, 2)}
            )

        # 직전 anal 액션
        action = str(old.get("action_label") or old.get("action") or "")
        if action:
            ignore_n = int(old.get("soft_exit_ignored_count") or 0)
            brief.prior_actions.append(
                {
                    "code": code,
                    "name": name,
                    "action": action,
                    "action_kind": str(old.get("action") or ""),
                    "score": old.get("score"),
                    "ignored": ignore_n,
                    "weight": round(w, 2),
                    "return_pct": round(ret, 2),
                }
            )

    # --- 리포트 줄 ---
    lines = ["[심층 리스크] (기계적 · 실제 보유)"]
    # 단일 종목 과다
    heavy = [p for p in pf.evaluated if pf.weight_pct(p) >= name_conc]
    if heavy:
        bits = [f"{p.holding.name or p.holding.code} {pf.weight_pct(p):.1f}%" for p in heavy[:4]]
        lines.append(f"* 종목 쏠림(≥{name_conc:g}%): " + " · ".join(bits))
    # 섹터
    hot_sec = [(s, w) for s, w in brief.sector_weights.items() if w >= sector_thr]
    if hot_sec:
        for s, w in hot_sec[:3]:
            names = ", ".join(sector_names[s][:3])
            lines.append(f"* 섹터 쏠림 {s} {w:.1f}% (≥{sector_thr:g}%): {names}")
    else:
        top = list(brief.sector_weights.items())[:3]
        if top:
            lines.append("* 섹터 상위: " + " · ".join(f"{s} {w:.1f}%" for s, w in top))

    if brief.peak_drawdowns:
        for row in sorted(brief.peak_drawdowns, key=lambda r: -r["drawdown"])[:3]:
            lines.append(
                f"* 고점 반납 {row['name']}: 고점 {row['peak']:+.1f}% → {row['now']:+.1f}% (반납 {row['drawdown']:.1f}%p)"
            )
    if brief.morning_deltas:
        for row in sorted(brief.morning_deltas, key=lambda r: -abs(r["delta"]))[:3]:
            lines.append(
                f"* 당일 변화 {row['name']}: 시초대비 {row['delta']:+.1f}%p ({row['morning']:+.1f}% → {row['now']:+.1f}%)"
            )
    if brief.stagnant:
        for row in sorted(brief.stagnant, key=lambda r: -r["days"])[:3]:
            lines.append(f"* 정체 후보 {row['name']}: 보유 {row['days']}일 · 수익 {row['return_pct']:+.1f}%")
    urgent = [a for a in brief.prior_actions if a.get("action_kind") in ("full_stop", "missed_stop_exit", "rebound_exit")]
    if urgent:
        for a in urgent[:3]:
            ign = f" · soft-exit 무시 {a['ignored']}회" if a.get("ignored") else ""
            lines.append(f"* 직전 분석 {a['name']}: {a['action']}{ign}")
    elif brief.prior_actions:
        for a in sorted(brief.prior_actions, key=lambda r: -abs(r.get("return_pct") or 0))[:2]:
            lines.append(f"* 직전 분석 {a['name']}: {a['action']} ({a['return_pct']:+.1f}%)")

    if len(lines) == 1:
        lines.append("* 특이 리스크 없음 (섹터·고점반납·당일급변·정체 기준 미충족)")

    brief.lines = lines
    brief.payload = {
        "sector_weights": brief.sector_weights,
        "peak_drawdowns": brief.peak_drawdowns[:5],
        "morning_deltas": brief.morning_deltas[:5],
        "stagnant": brief.stagnant[:5],
        "prior_actions": [
            {k: v for k, v in a.items() if k != "action_kind"} for a in brief.prior_actions[:8]
        ],
        "thresholds": {
            "concentration_pct": name_conc,
            "sector_pct": sector_thr,
            "peak_drawdown_pct": peak_thr,
        },
    }
    return brief


def build_cross_account_risk(*, host: str | None = None, exclude_account: str | None = None) -> CrossAccountRisk:
    """WR23: 등록된 전 타사 계좌 보유를 매입금액 기준으로 합산 (시세 없이 빠르게).

    동일 종목이 2계좌 이상 · 섹터 합산 비중 과다를 표시.
    exclude_account 은 사용하지 않음(전 계좌 합산이 목적) — 시그니처 호환용.
    """
    del exclude_account  # 명시적 미사용
    cfg = _cfg()
    out = CrossAccountRisk()
    if not bool(cfg.get("cross_account_risk", True)):
        return out
    sector_thr = float(cfg.get("cross_sector_pct", 50) or 50)
    dup_min = max(2, int(cfg.get("cross_dup_min_accounts", 2) or 2))

    try:
        from trading.external_account import manager
    except Exception:
        return out

    # code -> {accounts, name, cost}
    by_code: dict[str, dict] = {}
    sector_cost: dict[str, float] = defaultdict(float)
    total_cost = 0.0
    account_count = 0

    for account in manager.account_names():
        holdings = manager.holdings(account)
        if not holdings:
            continue
        account_count += 1
        for h in holdings:
            cost = float(h.cost)
            total_cost += cost
            row = by_code.setdefault(
                h.code,
                {"code": h.code, "name": h.name or h.code, "accounts": [], "cost": 0.0, "qty": 0},
            )
            if account not in row["accounts"]:
                row["accounts"].append(account)
            row["cost"] += cost
            row["qty"] += int(h.qty)
            sec = _sector_of(h.code, host)
            sector_cost[sec] += cost

    if account_count < 2 or total_cost <= 0:
        out.lines = ["[교차계좌 리스크]", "* 등록 계좌 1개 이하 또는 잔고 없음 — 합산 점검 생략"]
        out.payload = {"accounts": account_count, "total_cost": round(total_cost)}
        return out

    out.sector_weights = {
        s: round(c / total_cost * 100, 2) for s, c in sorted(sector_cost.items(), key=lambda x: -x[1])
    }
    for code, row in by_code.items():
        if len(row["accounts"]) >= dup_min:
            out.duplicates.append(
                {
                    "code": code,
                    "name": row["name"],
                    "accounts": list(row["accounts"]),
                    "qty": row["qty"],
                    "cost_share_pct": round(row["cost"] / total_cost * 100, 2),
                }
            )

    lines = [f"[교차계좌 리스크] (등록 {account_count}계좌 · 매입합산)"]
    if out.duplicates:
        for d in sorted(out.duplicates, key=lambda r: -r["cost_share_pct"])[:5]:
            acc = "+".join(d["accounts"])
            lines.append(
                f"* 중복보유 {d['name']}: {acc} · 수량 {d['qty']:,} · 합산비중 {d['cost_share_pct']:.1f}%"
            )
    else:
        lines.append("* 동일 종목 복수계좌 중복 없음")

    hot = [(s, w) for s, w in out.sector_weights.items() if w >= sector_thr]
    if hot:
        for s, w in hot[:3]:
            lines.append(f"* 합산 섹터 쏠림 {s} {w:.1f}% (≥{sector_thr:g}%)")
    else:
        top = list(out.sector_weights.items())[:3]
        if top:
            lines.append("* 합산 섹터 상위: " + " · ".join(f"{s} {w:.1f}%" for s, w in top))

    out.lines = lines
    out.payload = {
        "accounts": account_count,
        "total_cost": round(total_cost),
        "duplicates": out.duplicates,
        "sector_weights": out.sector_weights,
        "thresholds": {"dup_min_accounts": dup_min, "sector_pct": sector_thr},
    }
    return out


def format_depth_sections(pf, *, host: str | None = None) -> list[str]:
    """리포트에 붙일 심층+교차 섹션 줄 (빈 줄로 구분하지 않음 — 호출측 SEP)."""
    lines: list[str] = []
    brief = build_depth_brief(pf, host=host)
    if brief.lines:
        lines.extend(brief.lines)
    cross = build_cross_account_risk(host=host)
    if cross.lines and len(cross.lines) > 1:
        if lines:
            lines.append("")  # 섹션 구분 힌트 — report_format 에서 SEP 로 감쌈
        lines.extend(cross.lines)
    return lines


def enrich_diagnosis_payload(data: dict, pf, *, host: str | None = None) -> dict:
    """WR22: AI 계좌 종합 점검 JSON에 심층·교차 근거와 손실 최소화 플레이북을 붙인다."""
    cfg = _cfg()
    data = dict(data)
    if bool(cfg.get("depth_ai_enrich", True)):
        brief = build_depth_brief(pf, host=host)
        cross = build_cross_account_risk(host=host)
        if brief.payload:
            data["depth_risk"] = brief.payload
        if cross.payload and cross.payload.get("accounts", 0) >= 2:
            data["cross_account_risk"] = cross.payload
    try:
        from trading.loss_min_planner import build_loss_min_bundle

        data["loss_min_plans"] = build_loss_min_bundle(
            pf,
            depth_risk=data.get("depth_risk"),
            cross_account_risk=data.get("cross_account_risk"),
        )
    except Exception as exc:
        print(f"[watch-real-depth] loss_min: {exc}", flush=True)
        data.setdefault("loss_min_plans", {"enabled": False, "offset_plans": [], "available_playbooks": []})
    return data
