"""외부 계좌 손실 최소화 정량 플레이북 — 수수료·거래세 반영 상계·계단 손절·소액 정리 등.

네트워크·Gemini·텔레그램에 의존하지 않는다. pf 또는 analysis.rows 와
이미 계산된 depth_risk / cross_account_risk 만으로 동작한다.
주문은 내지 않고 조언·표시용 수치만 만든다.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")

PLAYBOOK_ORDER = (
    "OFFSET_PAIR",
    "SMALL_TRIM",
    "LOSS_BUFFER_STEP",
    "REBOUND_LIMIT_LADDER",
    "TIME_STOP_SWAP",
    "CROSS_DUP_DEOVERLAP",
)
PLAYBOOK_LABELS = {
    "OFFSET_PAIR": "수익·손실 상계",
    "SMALL_TRIM": "소액 손실 잡주 정리",
    "LOSS_BUFFER_STEP": "계단식 분할 손절",
    "REBOUND_LIMIT_LADDER": "반등 지정가 분할 탈출",
    "TIME_STOP_SWAP": "정체·저점수 종목 현금화",
    "CROSS_DUP_DEOVERLAP": "교차 중복·섹터 쏠림 축소",
}
NO_GAIN_REASON = "수익 실현 가능 종목 없음"

_DEFAULTS = {
    "loss_min_enabled": True,
    "offset_fee_tax_pct": 0.23,
    "offset_min_gain_pct": 3.0,
    "offset_gain_sell_ratio": 0.5,
    "offset_max_pairs": 3,
    "step_trim_ratio": 0.3,
    "small_position_pct": 5.0,
    "small_loss_max_krw": 500000,
}

_ACTION_KINDS = {
    "full_stop",
    "missed_stop_exit",
    "rebound_exit",
    "deep_loss_hold",
    "stagnant_exit",
    "full_take",
    "partial_take",
    "reduce",
    "strong_hold",
    "hold",
    "trail_protect",
}
_LABEL_TO_KIND = {
    "전량 손절": "full_stop",
    "손절 놓침·전량 정리": "missed_stop_exit",
    "반등 시 탈출": "rebound_exit",
    "심층 손실 관리": "deep_loss_hold",
    "정체 보유": "stagnant_exit",
    "전량 익절": "full_take",
    "부분 매도 50%": "partial_take",
    "비중 축소": "reduce",
    "강력 보유": "strong_hold",
    "보유 관망": "hold",
}


def _cfg(cfg: dict | None) -> dict:
    if cfg is None:
        try:
            from utils.settings import get_portfolio_advisor

            cfg = get_portfolio_advisor()
        except Exception:
            cfg = {}
    out = dict(_DEFAULTS)
    if isinstance(cfg, dict):
        out.update({k: cfg[k] for k in _DEFAULTS if k in cfg})
    return out


def _f(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        v = float(value)
        if v != v or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


def _i(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _money(n: float) -> str:
    v = int(round(n))
    sign = "+" if v > 0 else ""
    return f"{sign}{v:,}원"


def _plain(text: str) -> str:
    return _EMOJI.sub("", str(text or "")).strip()


def _kind_of(raw: Any) -> str:
    text = str(raw or "").strip()
    if text in _ACTION_KINDS:
        return text
    return _LABEL_TO_KIND.get(text, text)


def empty_bundle(*, enabled: bool = False, reason: str = "") -> dict:
    return {
        "enabled": enabled,
        "offset_plans": [],
        "offset_unavailable_reason": reason,
        "small_trims": [],
        "step_trims": [],
        "rebound_ladders": [],
        "time_stop_candidates": [],
        "cross_deoverlaps": [],
        "available_playbooks": [],
    }


def _action_rules(rules: Any) -> dict:
    base = {
        "hard_stop_pct": -8.0,
        "collapse_max_score": 45,
        "exit_score": 60,
        "hold_score": 70,
        "rebound_exit_ratio": 0.5,
        "cross_sector_pct": 50.0,
    }
    src = rules
    if src is None:
        try:
            from trading.position_action import ActionRules

            src = ActionRules.from_settings()
        except Exception:
            src = None
    if src is None:
        return base
    if isinstance(src, dict):
        for key in base:
            if key in src and src[key] is not None:
                base[key] = _f(src[key], base[key]) if key != "collapse_max_score" and key not in (
                    "exit_score",
                    "hold_score",
                ) else _i(src[key], int(base[key]))
        if "rebound_exit_ratio" in src:
            base["rebound_exit_ratio"] = _f(src.get("rebound_exit_ratio"), 0.5)
        return base
    for key, default in list(base.items()):
        val = getattr(src, key, None)
        if val is None:
            continue
        if key in ("collapse_max_score", "exit_score", "hold_score"):
            base[key] = _i(val, int(default))
        else:
            base[key] = _f(val, float(default))
    try:
        from utils.settings import get_portfolio_advisor

        adv = get_portfolio_advisor()
        if adv.get("cross_sector_pct") is not None:
            base["cross_sector_pct"] = _f(adv.get("cross_sector_pct"), 50.0)
    except Exception:
        pass
    return base


def _normalize_row(raw: Any, *, weight_pct: float | None = None) -> dict | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        code = str(raw.get("code") or "")
        name = str(raw.get("name") or code)
        qty = _i(raw.get("qty"))
        price = _f(raw.get("price"))
        avg = _f(raw.get("avg_price"))
        ret = raw.get("return_pct")
        pnl = raw.get("pnl_krw", raw.get("pnl"))
        weight = raw.get("weight_pct", weight_pct)
        score = raw.get("total_score", raw.get("score"))
        kind = _kind_of(raw.get("action_kind") or raw.get("recommended_action"))
        stagnant = bool(raw.get("stagnant")) or kind == "stagnant_exit" or "정체" in str(raw.get("recommended_action") or "")
        rebound = raw.get("rebound_target_price")
        floor = raw.get("final_floor_price")
    else:
        pos = getattr(raw, "position", raw)
        holding = getattr(pos, "holding", None)
        if holding is None:
            return None
        code = str(getattr(holding, "code", "") or "")
        name = str(getattr(holding, "name", "") or code)
        qty = _i(getattr(holding, "qty", 0))
        price = _f(getattr(pos, "price", 0))
        avg = _f(getattr(holding, "avg_price", 0))
        ret = getattr(pos, "return_pct", None)
        pnl = getattr(pos, "pnl", None)
        weight = getattr(raw, "weight_pct", weight_pct)
        score = getattr(raw, "total_score", None)
        action = getattr(raw, "action", None)
        kind = _kind_of(getattr(action, "kind", "") or getattr(action, "label", ""))
        label = str(getattr(action, "label", "") or "")
        stagnant = kind == "stagnant_exit" or "정체" in label
        guide = getattr(raw, "missed_guide", None)
        rebound = getattr(guide, "rebound_target_price", None) if guide is not None else None
        floor = getattr(guide, "final_floor_price", None) if guide is not None else None
    if qty <= 0 or price <= 0 or avg <= 0:
        return None
    if ret is None:
        ret = (price - avg) / avg * 100 if avg else 0.0
    if pnl is None:
        pnl = (price - avg) * qty
    score_i = None
    if score is not None:
        try:
            score_i = int(score)
        except (TypeError, ValueError):
            score_i = None
    rebound_i = _i(rebound) if rebound not in (None, "") else 0
    floor_i = _i(floor) if floor not in (None, "") else 0
    return {
        "code": code,
        "name": name or code,
        "qty": qty,
        "price": price,
        "avg_price": avg,
        "return_pct": round(_f(ret), 4),
        "pnl": _f(pnl),
        "weight_pct": round(_f(weight), 4),
        "score": score_i,
        "action_kind": kind,
        "stagnant": stagnant,
        "rebound_target_price": rebound_i if rebound_i > 0 else None,
        "final_floor_price": floor_i if floor_i > 0 else None,
    }


def collect_rows(source: Any) -> list[dict]:
    """ExternalPortfolio 또는 AccountAnalysis → 정규화 종목 행."""
    rows: list[dict] = []
    if source is None:
        return rows
    analysis_rows = getattr(source, "rows", None)
    pf = getattr(source, "portfolio", None)
    if analysis_rows:
        for raw in analysis_rows:
            item = _normalize_row(raw)
            if item:
                rows.append(item)
        return rows
    evaluated = getattr(source, "evaluated", None)
    if evaluated is None and pf is not None:
        evaluated = getattr(pf, "evaluated", None)
        source = pf
    if not evaluated:
        return rows
    weight_fn = getattr(source, "weight_pct", None)
    for pos in evaluated:
        w = None
        if callable(weight_fn):
            try:
                w = weight_fn(pos)
            except Exception:
                w = None
        item = _normalize_row(pos, weight_pct=w)
        if item:
            rows.append(item)
    return rows


def snapshot_from_source(source: Any) -> dict:
    pf = getattr(source, "portfolio", source)
    account = str(getattr(pf, "account", "") or getattr(source, "account", "") or "")
    rows = collect_rows(source)
    return {
        "account": account,
        "total_return_pct": round(_f(getattr(pf, "total_return_pct", 0.0)), 2),
        "total_pnl_krw": int(round(_f(getattr(pf, "total_pnl", 0.0)))),
        "position_returns": {r["code"]: round(r["return_pct"], 2) for r in rows if r.get("code")},
        "position_names": {r["code"]: r["name"] for r in rows if r.get("code")},
    }


def _fee_rate(cfg: dict) -> float:
    return max(0.0, _f(cfg.get("offset_fee_tax_pct"), 0.23)) / 100.0


def _gain_sell_qty(qty: int, ratio: float) -> int:
    if qty <= 0:
        return 0
    if qty == 1:
        return 1
    sold = max(1, int(qty * ratio))
    return min(qty, sold)


def _loss_priority(row: dict, rules: dict, cfg: dict) -> tuple:
    score = row.get("score")
    collapse = int(rules.get("collapse_max_score", 45))
    deep = score is not None and score < collapse and row["return_pct"] < 0
    kind_hit = row.get("action_kind") in ("full_stop", "missed_stop_exit")
    small = row["weight_pct"] < _f(cfg.get("small_position_pct"), 5.0) or abs(row["pnl"]) <= _f(
        cfg.get("small_loss_max_krw"), 500000
    )
    stagnant = bool(row.get("stagnant"))
    # lower tuple sorts first
    return (
        0 if deep else 1,
        0 if kind_hit else 1,
        0 if small else 1,
        0 if stagnant else 1,
        row["return_pct"],
    )


def build_profit_loss_offset_plans(rows: list[dict], cfg: dict | None = None, rules: Any = None) -> tuple[list[dict], str]:
    cfg = _cfg(cfg)
    rules = _action_rules(rules)
    fee = _fee_rate(cfg)
    min_gain = _f(cfg.get("offset_min_gain_pct"), 3.0)
    ratio = min(1.0, max(0.0, _f(cfg.get("offset_gain_sell_ratio"), 0.5)))
    max_pairs = max(0, _i(cfg.get("offset_max_pairs"), 3))

    gains = []
    for row in rows:
        if row["return_pct"] < min_gain or row["pnl"] <= 0:
            continue
        sell_qty = _gain_sell_qty(row["qty"], ratio)
        if sell_qty <= 0:
            continue
        proceeds = row["price"] * sell_qty
        cost = proceeds * fee
        net_gain = (row["price"] - row["avg_price"]) * sell_qty - cost
        if net_gain <= 0:
            continue
        gains.append({**row, "gain_sell_qty": sell_qty, "gain_proceeds": proceeds, "gain_cost": cost, "net_gain_krw": net_gain})
    gains.sort(key=lambda r: -r["net_gain_krw"])

    losses = [r for r in rows if r["pnl"] < 0]
    losses.sort(key=lambda r: _loss_priority(r, rules, cfg))

    if not gains:
        return [], NO_GAIN_REASON

    used_loss: set[str] = set()
    plans: list[dict] = []
    for gain in gains:
        if len(plans) >= max_pairs:
            break
        chosen = None
        for loss in losses:
            key = loss["code"] or loss["name"]
            if key in used_loss:
                continue
            unit_loss = (loss["avg_price"] - loss["price"]) + (loss["price"] * fee)
            if unit_loss <= 0:
                continue
            offset_qty = min(loss["qty"], int(gain["net_gain_krw"] // unit_loss))
            near = False
            if offset_qty == 0 and unit_loss <= gain["net_gain_krw"] * 1.5:
                offset_qty = 1
                near = True
            if offset_qty <= 0:
                continue
            loss_proceeds = loss["price"] * offset_qty
            loss_cost = loss_proceeds * fee
            net_loss = (loss["price"] - loss["avg_price"]) * offset_qty - loss_cost
            net_combined = gain["net_gain_krw"] + net_loss
            freed = (gain["gain_proceeds"] - gain["gain_cost"]) + (loss_proceeds - loss_cost)
            remaining = max(0, loss["qty"] - offset_qty)
            note = (
                f"수익 실현 {_money(gain['net_gain_krw'])}과 상계해 손실 {offset_qty}주 정리, "
                f"합산 {_money(net_combined)} / 현금 {int(round(freed)):,}원 회수"
            )
            if near:
                self_pay = max(0.0, -net_combined)
                note += f" (본전 미달, 1주 근접 상계·자부담 {_money(-self_pay) if self_pay else '0원'})"
            chosen = {
                "gain_name": gain["name"],
                "gain_code": gain["code"],
                "gain_sell_qty": gain["gain_sell_qty"],
                "gain_return_pct": round(gain["return_pct"], 2),
                "net_gain_krw": int(round(gain["net_gain_krw"])),
                "loss_name": loss["name"],
                "loss_code": loss["code"],
                "loss_sell_qty": offset_qty,
                "loss_return_pct": round(loss["return_pct"], 2),
                "net_combined_krw": int(round(net_combined)),
                "freed_cash_krw": int(round(freed)),
                "remaining_loss_qty": remaining,
                "near_offset": near,
                "note": note,
            }
            used_loss.add(key)
            break
        if chosen:
            plans.append(chosen)
    reason = "" if plans else NO_GAIN_REASON if not gains else ""
    if not plans and gains:
        reason = "상계 가능한 손실 종목 없음"
    return plans, reason


def _small_trims(rows: list[dict], cfg: dict) -> list[dict]:
    fee = _fee_rate(cfg)
    small_w = _f(cfg.get("small_position_pct"), 5.0)
    small_loss = _f(cfg.get("small_loss_max_krw"), 500000)
    out = []
    for row in rows:
        if row["pnl"] >= 0:
            continue
        if not (row["weight_pct"] < small_w or abs(row["pnl"]) <= small_loss):
            continue
        proceeds = row["price"] * row["qty"]
        cost = proceeds * fee
        realized = (row["price"] - row["avg_price"]) * row["qty"] - cost
        out.append(
            {
                "name": row["name"],
                "code": row["code"],
                "qty": row["qty"],
                "weight_pct": round(row["weight_pct"], 2),
                "realized_loss_krw": int(round(realized)),
                "freed_cash_krw": int(round(proceeds - cost)),
                "return_pct": round(row["return_pct"], 2),
            }
        )
    out.sort(key=lambda r: r["realized_loss_krw"])
    return out[:4]


def _step_trims(rows: list[dict], cfg: dict, rules: dict) -> list[dict]:
    fee = _fee_rate(cfg)
    hard = _f(rules.get("hard_stop_pct"), -8.0)
    ratio = min(1.0, max(0.0, _f(cfg.get("step_trim_ratio"), 0.3)))
    out = []
    for row in rows:
        if row["qty"] < 2 or row["return_pct"] > hard:
            continue
        trim_qty = max(1, int(row["qty"] * ratio))
        if trim_qty >= row["qty"]:
            trim_qty = row["qty"] - 1
        if trim_qty <= 0:
            continue
        proceeds = row["price"] * trim_qty
        cost = proceeds * fee
        realized = (row["price"] - row["avg_price"]) * trim_qty - cost
        remain = row["qty"] - trim_qty
        defense = remain * row["price"] * 0.05
        out.append(
            {
                "name": row["name"],
                "code": row["code"],
                "qty": row["qty"],
                "trim_qty": trim_qty,
                "remain_qty": remain,
                "return_pct": round(row["return_pct"], 2),
                "realized_loss_krw": int(round(realized)),
                "freed_cash_krw": int(round(proceeds - cost)),
                "extra_drop_defense_krw": int(round(defense)),
                "step_trim_ratio": ratio,
            }
        )
    out.sort(key=lambda r: r["return_pct"])
    return out[:3]


def _rebound_ladders(rows: list[dict], rules: dict, cfg: dict) -> list[dict]:
    fee = _fee_rate(cfg)
    ratio = min(1.0, max(0.0, _f(rules.get("rebound_exit_ratio"), 0.5)))
    out = []
    for row in rows:
        target = row.get("rebound_target_price")
        floor = row.get("final_floor_price")
        if not target or not floor or row["pnl"] >= 0:
            continue
        sell_qty = row["qty"] if row["qty"] == 1 else max(1, int(row["qty"] * ratio))
        sell_qty = min(row["qty"], sell_qty)
        remain = row["qty"] - sell_qty
        target_pnl = (target - row["avg_price"]) * sell_qty - (target * sell_qty * fee)
        floor_loss = (floor - row["avg_price"]) * max(remain, 1 if remain == 0 else remain) - (
            floor * max(remain, 0) * fee
        )
        if remain == 0:
            floor_loss = (floor - row["avg_price"]) * row["qty"] - (floor * row["qty"] * fee)
        out.append(
            {
                "name": row["name"],
                "code": row["code"],
                "qty": row["qty"],
                "sell_qty": sell_qty,
                "remain_qty": remain,
                "rebound_target_price": int(target),
                "final_floor_price": int(floor),
                "rebound_exit_ratio": ratio,
                "target_pnl_krw": int(round(target_pnl)),
                "floor_loss_krw": int(round(floor_loss)),
                "return_pct": round(row["return_pct"], 2),
            }
        )
    return out[:3]


def _time_stops(rows: list[dict], rules: dict, cfg: dict) -> list[dict]:
    fee = _fee_rate(cfg)
    exit_score = int(rules.get("exit_score", 60))
    hold_score = int(rules.get("hold_score", 70))
    leaders = [r for r in rows if r.get("score") is not None and r["score"] >= hold_score]
    leader_txt = ", ".join(f"{r['name']} {r['score']}점" for r in leaders[:3]) or "고점수 보유 없음"
    out = []
    for row in rows:
        low = row.get("score") is not None and row["score"] < exit_score and row["pnl"] < 0
        if not (row.get("stagnant") or low):
            continue
        proceeds = row["price"] * row["qty"]
        cash = proceeds * (1 - fee)
        realized = (row["price"] - row["avg_price"]) * row["qty"] - proceeds * fee
        out.append(
            {
                "name": row["name"],
                "code": row["code"],
                "qty": row["qty"],
                "score": row.get("score"),
                "stagnant": bool(row.get("stagnant")),
                "return_pct": round(row["return_pct"], 2),
                "freed_cash_krw": int(round(cash)),
                "realized_krw": int(round(realized)),
                "leader_compare": leader_txt,
                "note": "신규 매수 없이 현금 대기 또는 고점수 기존 종목 비중 방어",
            }
        )
    return out[:3]


def _local_account_lots(code: str) -> list[dict]:
    try:
        from trading.external_account import manager
    except Exception:
        return []
    lots = []
    try:
        names = manager.account_names()
    except Exception:
        return []
    for account in names:
        try:
            holdings = manager.holdings(account)
        except Exception:
            continue
        for h in holdings:
            if str(getattr(h, "code", "")) == code:
                lots.append(
                    {
                        "account": account,
                        "avg_price": _f(getattr(h, "avg_price", 0)),
                        "qty": _i(getattr(h, "qty", 0)),
                        "name": str(getattr(h, "name", "") or code),
                    }
                )
    return lots


def _cross_deoverlaps(rows: list[dict], cross: dict | None, rules: dict, account: str) -> list[dict]:
    if not isinstance(cross, dict):
        return []
    sector_thr = _f((cross.get("thresholds") or {}).get("sector_pct"), rules.get("cross_sector_pct", 50))
    duplicates = cross.get("duplicates") or []
    sector_weights = cross.get("sector_weights") or {}
    hot = [(s, _f(w)) for s, w in sector_weights.items() if _f(w) >= sector_thr]
    by_code = {r["code"]: r for r in rows if r.get("code")}
    out = []
    for dup in duplicates:
        if not isinstance(dup, dict):
            continue
        code = str(dup.get("code") or "")
        lots = _local_account_lots(code) if code else []
        worse = None
        if lots:
            worse = max(lots, key=lambda x: (x["avg_price"], -x["qty"]))
            here = by_code.get(code)
            if here is not None:
                # 현재 계좌 수익률이 더 낮으면 현재 계좌를 우선
                others = [x for x in lots if x["account"] != account]
                if others and here["avg_price"] >= max(x["avg_price"] for x in lots):
                    worse = {"account": account, "avg_price": here["avg_price"], "qty": here["qty"], "name": here["name"]}
        target_account = (worse or {}).get("account") or account
        here = by_code.get(code)
        trim_qty = 0
        if here and target_account == account:
            trim_qty = 1 if here["qty"] == 1 else max(1, int(here["qty"] * 0.3))
        out.append(
            {
                "kind": "duplicate",
                "name": str(dup.get("name") or (here or {}).get("name") or code),
                "code": code,
                "accounts": list(dup.get("accounts") or []),
                "reduce_account": target_account,
                "trim_qty": trim_qty,
                "avg_price": int(round(_f((worse or {}).get("avg_price")))),
                "cost_share_pct": _f(dup.get("cost_share_pct")),
                "note": (
                    f"중복 {dup.get('name') or code}: {target_account}에서 "
                    f"{trim_qty or '일부'}주 축소해 합산 노출을 낮춤"
                ),
            }
        )
    for sector, weight in hot:
        members = [r for r in rows if r["weight_pct"] > 0]
        # 섹터 매핑 없이 현재 계좌 최대 비중 종목을 축소 후보로만 제시
        if not members:
            continue
        top = max(members, key=lambda r: r["weight_pct"])
        trim_qty = 1 if top["qty"] == 1 else max(1, int(top["qty"] * 0.2))
        out.append(
            {
                "kind": "sector",
                "name": top["name"],
                "code": top["code"],
                "sector": sector,
                "sector_weight_pct": round(weight, 2),
                "reduce_account": account,
                "trim_qty": trim_qty,
                "note": f"합산 섹터 {sector} {weight:.1f}% — {account} {top['name']} {trim_qty}주 축소 검토",
            }
        )
    return out[:3]


def available_playbooks(bundle: dict) -> list[str]:
    mapping = {
        "OFFSET_PAIR": bundle.get("offset_plans"),
        "SMALL_TRIM": bundle.get("small_trims"),
        "LOSS_BUFFER_STEP": bundle.get("step_trims"),
        "REBOUND_LIMIT_LADDER": bundle.get("rebound_ladders"),
        "TIME_STOP_SWAP": bundle.get("time_stop_candidates"),
        "CROSS_DUP_DEOVERLAP": bundle.get("cross_deoverlaps"),
    }
    return [name for name in PLAYBOOK_ORDER if mapping.get(name)]


def build_loss_min_bundle(
    source: Any,
    *,
    depth_risk: dict | None = None,
    cross_account_risk: dict | None = None,
    rules: Any = None,
    cfg: dict | None = None,
) -> dict:
    """정량 손실 최소화 번들. 실패해도 빈 번들을 돌려 호출측을 중단하지 않는다."""
    del depth_risk  # 심층 수치는 호출측이 이미 계산 — 플레이북은 행·교차 리스크만 사용
    try:
        cfg = _cfg(cfg)
        if not bool(cfg.get("loss_min_enabled", True)):
            return empty_bundle(enabled=False, reason="loss_min_enabled off")
        rule_map = _action_rules(rules if rules is not None else getattr(source, "rules", None))
        if getattr(source, "effective_hard_pct", None) is not None:
            rule_map["hard_stop_pct"] = _f(source.effective_hard_pct, rule_map["hard_stop_pct"])
        rows = collect_rows(source)
        offset_plans, reason = build_profit_loss_offset_plans(rows, cfg, rule_map)
        account = ""
        pf = getattr(source, "portfolio", source)
        account = str(getattr(pf, "account", "") or "")
        bundle = {
            "enabled": True,
            "offset_plans": offset_plans,
            "offset_unavailable_reason": reason if not offset_plans else "",
            "small_trims": _small_trims(rows, cfg),
            "step_trims": _step_trims(rows, cfg, rule_map),
            "rebound_ladders": _rebound_ladders(rows, rule_map, cfg),
            "time_stop_candidates": _time_stops(rows, rule_map, cfg),
            "cross_deoverlaps": _cross_deoverlaps(rows, cross_account_risk, rule_map, account),
            "available_playbooks": [],
        }
        if not offset_plans and not bundle["offset_unavailable_reason"]:
            bundle["offset_unavailable_reason"] = reason or NO_GAIN_REASON
        bundle["available_playbooks"] = available_playbooks(bundle)
        return bundle
    except Exception as exc:
        print(f"[loss-min] bundle 실패: {exc}", flush=True)
        return empty_bundle(enabled=False, reason=f"계산 실패: {exc}"[:80])


def _pick_playbook(bundle: dict, preferred: str | None) -> str:
    available = list(bundle.get("available_playbooks") or [])
    if preferred and preferred in available:
        return preferred
    if bundle.get("offset_plans"):
        return "OFFSET_PAIR"
    for name in PLAYBOOK_ORDER:
        if name in available and name != "OFFSET_PAIR":
            return name
    return available[0] if available else ""


def format_playbook_fallback(bundle: dict | None, playbook: str | None = None, *, limit: int = 4) -> list[str]:
    """플레이북 수치로 만든 폴백 조언. 이모지 없음."""
    bundle = bundle or {}
    chosen = _pick_playbook(bundle, playbook)
    lines: list[str] = []
    if bundle.get("offset_plans"):
        for plan in bundle.get("offset_plans") or []:
            lines.append(
                f"[상계] {plan['gain_name']} {plan['gain_sell_qty']}주 부분 익절 "
                f"({_money(plan['net_gain_krw'])}, 세후) + {plan['loss_name']} {plan['loss_sell_qty']}주 상계 매도, "
                f"합산 {_money(plan['net_combined_krw'])} / 현금 {plan['freed_cash_krw']:,}원"
            )
    for row in bundle.get("small_trims") or []:
        lines.append(
            f"[소액정리] {row['name']}(비중 {row['weight_pct']:.1f}%) {row['qty']}주 전량 정리 시 "
            f"확정손실 {_money(row['realized_loss_krw'])} / 현금 {row['freed_cash_krw']:,}원 회수"
        )
    for row in bundle.get("step_trims") or []:
        pct = int(round(_f(row.get("step_trim_ratio"), 0.3) * 100))
        lines.append(
            f"[계단손절] {row['name']} {row['trim_qty']}주({pct}%) 먼저 정리, "
            f"확정손실 {_money(row['realized_loss_krw'])} / 현금 {row['freed_cash_krw']:,}원, "
            f"잔여 {row['remain_qty']}주 추가 -5% 시 방어 {row['extra_drop_defense_krw']:,}원"
        )
    for row in bundle.get("rebound_ladders") or []:
        pct = int(round(_f(row.get("rebound_exit_ratio"), 0.5) * 100))
        lines.append(
            f"[반등탈출] {row['name']} 지정가 {row['rebound_target_price']:,}원 {row['sell_qty']}주({pct}%) 매도, "
            f"{row['final_floor_price']:,}원 이탈 시 잔여 손절 (예상 {_money(row['floor_loss_krw'])})"
        )
    for row in bundle.get("time_stop_candidates") or []:
        lines.append(
            f"[정체교체] {row['name']} {row['qty']}주 정리 시 현금 {row['freed_cash_krw']:,}원 확보, "
            f"고점수 대비 {row['leader_compare']} — {row['note']}"
        )
    for row in bundle.get("cross_deoverlaps") or []:
        lines.append(f"[교차축소] {row['note']}")
    if not lines and bundle.get("offset_unavailable_reason"):
        lines.append(f"[상계불가] {bundle['offset_unavailable_reason']}")
    # 선택 플레이북 줄이 앞에 오도록 재정렬
    if chosen:
        tag = {
            "OFFSET_PAIR": "[상계]",
            "SMALL_TRIM": "[소액정리]",
            "LOSS_BUFFER_STEP": "[계단손절]",
            "REBOUND_LIMIT_LADDER": "[반등탈출]",
            "TIME_STOP_SWAP": "[정체교체]",
            "CROSS_DUP_DEOVERLAP": "[교차축소]",
        }.get(chosen, "")
        if tag:
            head = [ln for ln in lines if ln.startswith(tag)]
            tail = [ln for ln in lines if not ln.startswith(tag)]
            lines = head + tail
    cleaned = [_plain(ln) for ln in lines if _plain(ln)]
    return cleaned[: max(1, limit)] if cleaned else []


def format_loss_min_report(
    account: str,
    bundle: dict | None,
    *,
    delta: dict | None = None,
    playbook: str | None = None,
    when: datetime | None = None,
) -> list[str]:
    """텔레그램용 손실 최소화 진단 블록. 이모지·장식 기호는 구조 기호만."""
    bundle = bundle or empty_bundle()
    if not bundle.get("enabled") and not bundle.get("available_playbooks"):
        return []
    stamp = (when or datetime.now()).strftime("%H:%M")
    chosen = _pick_playbook(bundle, playbook)
    label = PLAYBOOK_LABELS.get(chosen, chosen or "해당 없음")
    lines = [
        "====================",
        f"[{account}] AI 손실 최소화 진단 ({stamp})",
        "====================",
        "[1] 직전 대비 변화",
    ]
    delta = delta or {}
    if delta.get("has_prev"):
        pnl_d = int(round(_f(delta.get("total_pnl_krw_delta"))))
        ret_d = _f(delta.get("total_return_pct_delta"))
        lines.append(f"* 총 손익 변화: {pnl_d:+,}원 ({ret_d:+.2f}%p)")
        movers = delta.get("movers") or []
        if movers:
            bits = []
            for m in movers[:3]:
                bits.append(f"[{m.get('name') or m.get('code')}] {_f(m.get('delta_pct')):+.1f}%p")
            lines.append("* 변동 주요 종목: " + " / ".join(bits))
        else:
            lines.append("* 변동 주요 종목: 없음")
    else:
        lines.append("* 총 손익 변화: 직전 조언 없음")
        lines.append("* 변동 주요 종목: 비교 기준 없음")
    lines.append("")
    if chosen:
        lines.append(f"[2] 이번 회차 핵심 관점: {chosen} ({label})")
    else:
        lines.append("[2] 이번 회차 핵심 관점: 해당 플레이북 없음")
    body = format_playbook_fallback(bundle, chosen or None, limit=6)
    if not bundle.get("offset_plans"):
        body = [ln for ln in body if not ln.startswith("[상계]")]
        if bundle.get("offset_unavailable_reason"):
            lines.append(f"* [상계불가] {bundle['offset_unavailable_reason']}")
    for ln in body:
        lines.append(f"* {ln}" if not ln.startswith("*") else ln)
    if body:
        lines.append(f"> 요약: {body[0]}")
    else:
        lines.append("> 요약: 수치화할 손실 최소화 실행안이 없습니다.")
    lines.append("====================")
    return [_plain(ln) for ln in lines]


def code_playbook_map(bundle: dict | None) -> dict[str, str]:
    bundle = bundle or {}
    out: dict[str, str] = {}
    for row in bundle.get("rebound_ladders") or []:
        if row.get("code"):
            out[row["code"]] = "REBOUND_LIMIT_LADDER"
    for row in bundle.get("step_trims") or []:
        if row.get("code") and row["code"] not in out:
            out[row["code"]] = "LOSS_BUFFER_STEP"
    return out
