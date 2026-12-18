"""auto Gemini 고도화 — AG1–3 + AG4 타이밍 · AG5 추매 · AG6 매도순위.

주문은 cascade/panic/sell execute 경로만. Gemini만으로 kt10001 호출 금지.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable

from trading.expert_review import ReviewResult
from utils.gemini import extract_text, is_quota_error, last_model_used, post_gemini

LOG = "[auto-gemini]"

_TRANCHE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "action": {"type": "STRING", "enum": ["CONTINUE", "HALF", "HALT"]},
            "rationale": {"type": "STRING"},
        },
        "required": ["code", "action", "rationale"],
    },
}

_BASKET_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "action": {"type": "STRING", "enum": ["keep", "scale_half", "skip"]},
            "rationale": {"type": "STRING"},
        },
        "required": ["code", "action", "rationale"],
    },
}


def apply_review_to_panic(
    orders: list, review: ReviewResult | None, mode: str
) -> tuple[list, list]:
    """패닉 ADD Gemini 반영. returns (유지 orders, soft 제외 목록).

    display: 변경 없음 · soft: CAUTION budget_pct ½ · REJECT 제외 ·
    strict: REJECT 는 y_excluded (y 전체에서 빠짐, 번호 선택만).
    review SKIP/없음 → fail-open.
    """
    mode = (mode or "soft").strip().lower()
    if mode not in ("display", "soft", "strict") or review is None or review.skipped:
        return list(orders), []
    kept: list = []
    excluded: list = []
    for o in orders:
        v = review.verdicts.get(o.code)
        if v is None:
            kept.append(o)
            continue
        verdict = (v.verdict or "").upper()
        if verdict == "CAUTION" and mode in ("soft", "strict"):
            if getattr(o, "orig_budget_pct", 0) <= 0:
                o.orig_budget_pct = int(o.budget_pct)
            new_pct = max(10, int(o.budget_pct) // 2)
            if new_pct < o.budget_pct:
                o.gemini_note = f"AI CAUTION 배정 {o.orig_budget_pct}%→{new_pct}%"
                o.budget_pct = new_pct
            kept.append(o)
        elif verdict == "REJECT":
            o.gemini_note = f"AI REJECT ({v.summary or '보류'})"
            if mode == "soft":
                excluded.append(o)
            else:
                o.y_excluded = True
                kept.append(o)
        else:
            if verdict == "APPROVE":
                o.gemini_note = o.gemini_note or "AI APPROVE"
            kept.append(o)
    return kept, excluded


def apply_tranche_gemini_gate(
    result, cfg: dict, *, progress: Callable[[str], None] | None = None
) -> None:
    """기본 3분할의 2·3차(step 1~2)만 CONTINUE/HALF/HALT.

    소액 연장(step≥MAX_STEP, 4~7회)은 정책 경로라 이 게이트 대상에서 제외한다.
    confirm 모드에서 HALT 는 기본(tranche_halt_soften) ½배정으로 완화 — '3차라서' 같은
    막연한 중단으로 미주문이 나지 않게 한다.
    """
    from trading.fractional_manager import MAX_STEP

    mode = str(cfg.get("tranche_gemini", "confirm") or "off").lower()
    if mode not in ("advisory", "confirm"):
        return
    halt_soften = bool(cfg.get("tranche_halt_soften", True))
    extended_n = sum(
        1
        for c in result.ranked
        if not c.skip and int(getattr(c, "step", 0) or 0) >= MAX_STEP
    )
    # step 1·2 = 기본 2·3차만. step≥3(소액연장)은 게이트 제외.
    targets = [
        c
        for c in result.ranked
        if not c.skip and 1 <= int(getattr(c, "step", 0) or 0) < MAX_STEP
    ]
    if not targets:
        bit = f" · 소액연장 {extended_n}종 게이트제외" if extended_n else ""
        result.tranche_gate_summary = f"분할회차 게이트: 대상 없음 (기본 2·3차){bit}"
        return
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[auto buy]",
                f"AI 분할 회차 검토 중 ({len(targets)}종목 · {mode})",
                "기본 3분할의 2·3차만 CONTINUE/HALF/HALT로 판단합니다 (소액연장 4~7회 제외).",
                "테시스 붕괴·급등 추격만 HALT 후보 — '이미 N차'만으로는 중단하지 않습니다.",
            )
        )
    rows = []
    for c in targets:
        rows.append(
            {
                "code": c.code,
                "name": c.name,
                "score": c.score,
                "filled_step": int(c.step or 0),
                "this_buy_step": int(c.next_step or 0),
                "max_base_step": MAX_STEP,
                "sd": c.sd_score,
                "chart": c.chart_score,
                "held": bool(c.adding),
                "return_hint": f"평단 {c.held_avg}" if c.held_avg else "",
            }
        )
    prompt = (
        "당신은 국내 주식 트레이더입니다. 기본 3분할 매수에서 이미 1차 이상 체결된 종목의 "
        f"다음 회차(2/{MAX_STEP} 또는 {MAX_STEP}/{MAX_STEP}) 집행 여부를 판단하세요.\n"
        "filled_step=이미 체결된 회차, this_buy_step=이번 주문 회차입니다. "
        f"this_buy_step≤{MAX_STEP} 이면 아직 기본 분할 안입니다.\n"
        "action: CONTINUE(그대로) / HALF(배정 절반) / HALT(이번 회차 중단).\n"
        "HALT는 테시스 붕괴·급등 추격·뚜렷한 악화에만 쓰세요. "
        f"'이미 {MAX_STEP}차라서'·'추가 기대수익 낮다'만으로는 HALT 하지 말고 HALF/CONTINUE.\n"
        "주문 문구 금지. JSON 배열만.\n\n"
        f"[후보]\n{json.dumps(rows, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _TRANCHE_SCHEMA,
        },
    }
    try:
        payload_out, error = post_gemini(body, log_tag="auto-tranche")
        if error:
            msg = f"분할회차 SKIP — {error[:60]}"
            if is_quota_error(error):
                msg = f"분할회차 SKIP — 한도 ({error[:40]})"
            result.tranche_gate_summary = msg
            return
        text, err = extract_text(payload_out)
        if err:
            result.tranche_gate_summary = f"분할회차 SKIP — {err[:60]}"
            return
        data = json.loads(text or "[]")
    except Exception as exc:
        result.tranche_gate_summary = f"분할회차 오류 — {exc}"[:80]
        print(f"{LOG} tranche: {exc}", flush=True)
        return

    cont = half = halt = halt_to_half = 0
    by_code = {c.code: c for c in targets}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        action = str(row.get("action") or "CONTINUE").upper()
        rationale = str(row.get("rationale") or "").strip()[:80]
        c = by_code.get(code)
        if c is None:
            continue
        c.tranche_action = action
        if mode == "advisory":
            if action == "HALT":
                halt += 1
            elif action == "HALF":
                half += 1
            else:
                cont += 1
            continue
        if action == "HALT":
            if halt_soften:
                halt_to_half += 1
                c.gemini_scale = min(float(getattr(c, "gemini_scale", 1.0) or 1.0), 0.5)
                note = (
                    f"AI 분할 HALT→½ — {rationale}"
                    if rationale
                    else "AI 분할 HALT→½"
                )
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
                c.tranche_action = "HALT→HALF"
            else:
                halt += 1
                c.skip = f"AI 분할 HALT — {rationale or '회차 중단'}"
                c.qty = 0
        elif action == "HALF":
            half += 1
            c.gemini_scale = min(float(getattr(c, "gemini_scale", 1.0) or 1.0), 0.5)
            note = f"AI 분할 HALF — {rationale}" if rationale else "AI 분할 HALF"
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
        else:
            cont += 1
    tag = "advisory" if mode == "advisory" else "confirm"
    bits = [
        f"분할회차 {tag} · {len(targets)}종목 → CONTINUE {cont} · HALF {half} · HALT {halt}"
    ]
    if halt_to_half:
        bits.append(f"HALT→½ {halt_to_half}")
    if extended_n:
        bits.append(f"소액연장제외 {extended_n}")
    result.tranche_gate_summary = " · ".join(bits)


def _sector_label(c) -> str:
    fit = getattr(c, "sector", None)
    if fit is None:
        return "미분류"
    sec = getattr(fit, "sector", None)
    if sec is not None:
        return str(getattr(sec, "name", None) or getattr(sec, "code", "") or "미분류")
    return str(getattr(fit, "kind", None) or "미분류")


def apply_buy_basket_gate(
    result, portfolio, cfg: dict, *, progress: Callable[[str], None] | None = None
) -> None:
    """이번 매수 후보+보유 섹터 집중 → soft scale/skip."""
    mode = str(cfg.get("basket_gate", "confirm") or "off").lower()
    if mode not in ("advisory", "confirm"):
        return
    warn_pct = float(cfg.get("buy_concentration_warn_pct", 40))
    active = [c for c in result.ranked if not c.skip]
    if len(active) < 2 and (portfolio is None or not getattr(portfolio, "positions", None)):
        result.basket_gate_summary = "바스켓게이트: 후보 부족"
        return
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[auto buy]",
                f"AI 매수 바스켓 집중 검토 중 ({len(active)}후보 · {mode})",
                "이번 매수 후보와 보유 포지션의 섹터 쏠림을 함께 봅니다.",
                "특정 테마 과밀이면 soft scale/skip으로 분산을 맞춥니다.",
            )
        )

    from trading.portfolio_manager import stock_sector

    held_sectors: list[str] = []
    held_rows = []
    if portfolio is not None:
        for code, pos in portfolio.positions.items():
            sec = stock_sector(code) or "미분류"
            held_sectors.append(sec)
            held_rows.append(
                {
                    "code": code,
                    "name": pos.name or code,
                    "sector": sec,
                    "weight_hint": round(pos.evaluation, 0),
                }
            )
    cand_sectors = [_sector_label(c) for c in active]
    combined = held_sectors + cand_sectors
    counts = Counter(combined)
    top_sec, top_cnt = counts.most_common(1)[0] if counts else ("", 0)
    conc_pct = (top_cnt / len(combined) * 100) if combined else 0.0
    rule_lines: list[str] = []
    if conc_pct >= warn_pct and top_sec:
        rule_lines.append(f"섹터 집중 경고: {top_sec} {top_cnt}/{len(combined)} ({conc_pct:.0f}% ≥ {warn_pct:g}%)")

    payload = {
        "warn_pct": warn_pct,
        "concentration": {"sector": top_sec, "pct": round(conc_pct, 1)},
        "held": held_rows[:15],
        "candidates": [
            {
                "code": c.code,
                "name": c.name,
                "score": c.score,
                "sector": _sector_label(c),
                "step": c.step,
            }
            for c in active
        ],
    }
    prompt = (
        "당신은 포트폴리오 리스크 매니저입니다. 보유+이번 auto buy 후보 JSON을 보고 "
        "동일 섹터 과집중을 줄이세요.\n"
        "후보 code 에 대해 action=keep|scale_half|skip 과 rationale(40자).\n"
        "SKIP(skip)은 같은 섹터가 계좌를 거의 독점하고 점수가 낮아 추가 매수가 위험한 "
        "심각한 경우만. 그 외 집중은 scale_half. 고득점(65↑)은 skip 금지, 필요하면 scale_half.\n"
        "신규 매수 추천 금지. 이미 skip 된 종목은 입력에 없음. JSON 배열만.\n\n"
        f"[데이터]\n{json.dumps(payload, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _BASKET_SCHEMA,
        },
    }
    lines = list(rule_lines)
    try:
        payload_out, error = post_gemini(body, log_tag="auto-basket")
        if error:
            lines.append(f"바스켓게이트 SKIP — {error[:60]}")
            result.basket_gate_summary = " · ".join(lines)[:120]
            result.basket_gate_lines = lines
            return
        text, err = extract_text(payload_out)
        if err:
            lines.append(f"바스켓게이트 SKIP — {err[:60]}")
            result.basket_gate_summary = " · ".join(lines)[:120]
            result.basket_gate_lines = lines
            return
        data = json.loads(text or "[]")
    except Exception as exc:
        lines.append(f"바스켓게이트 오류 — {exc}"[:60])
        result.basket_gate_summary = " · ".join(lines)[:120]
        result.basket_gate_lines = lines
        print(f"{LOG} basket: {exc}", flush=True)
        return

    by_code = {c.code: c for c in active}
    kept = half = skipped = 0
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        action = str(row.get("action") or "keep").lower()
        rationale = str(row.get("rationale") or "").strip()[:50]
        c = by_code.get(code)
        if c is None:
            continue
        if mode == "advisory":
            lines.append(f"{c.name}: {action} — {rationale}"[:80])
            if action == "skip":
                skipped += 1
            elif action == "scale_half":
                half += 1
            else:
                kept += 1
            continue
        if action == "skip":
            # 섹터 집중은 기본 ½. 점수 낮고 설정이 skip 허용일 때만 미주문.
            soften = bool(cfg.get("basket_skip_to_half", True)) or int(c.score) >= int(cfg.get("auto_place_above", 65))
            if soften:
                half += 1
                c.gemini_scale = min(c.gemini_scale, 0.5)
                note = f"AI 바스켓 skip→½ — {rationale or '섹터 집중'}"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            else:
                skipped += 1
                c.skip = f"AI 바스켓 skip — {rationale or '섹터 집중'}"
                c.qty = 0
        elif action == "scale_half":
            half += 1
            c.gemini_scale = min(c.gemini_scale, 0.5)
            note = f"AI 바스켓 ½ — {rationale}" if rationale else "AI 바스켓 ½"
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
        else:
            kept += 1
    if last_model_used():
        lines.append(f"model {last_model_used()}")
    tag = "advisory" if mode == "advisory" else "confirm"
    summary = f"바스켓게이트 {tag} · keep {kept} · ½ {half} · skip {skipped}"
    if rule_lines:
        summary = f"{rule_lines[0]} · {summary}"
    result.basket_gate_summary = summary[:160]
    result.basket_gate_lines = lines[:8]


_TIMING_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "action": {"type": "STRING", "enum": ["OK", "WAIT", "SCALE"]},
            "rationale": {"type": "STRING"},
        },
        "required": ["code", "action", "rationale"],
    },
}

_SCALE_IN_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "action": {"type": "STRING", "enum": ["CONTINUE", "HALF", "HALT"]},
            "rationale": {"type": "STRING"},
        },
        "required": ["code", "action", "rationale"],
    },
}

_SELL_RANK_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "priority": {"type": "INTEGER"},
            "rationale": {"type": "STRING"},
        },
        "required": ["code", "priority", "rationale"],
    },
}


def apply_buy_timing_gate(
    result, cfg: dict, *, progress: Callable[[str], None] | None = None
) -> None:
    """고득점(auto_place_above↑) 신규 1차 진입 타이밍 OK/WAIT/SCALE."""
    mode = str(cfg.get("buy_timing", "confirm") or "off").lower()
    if mode not in ("advisory", "confirm"):
        return
    place_above = int(cfg.get("auto_place_above", 65))
    targets = [
        c
        for c in result.ranked
        if not c.skip
        and int(getattr(c, "step", 0) or 0) == 0
        and not c.adding
        and int(c.score) >= place_above
    ]
    if not targets:
        result.timing_gate_summary = f"고득점타이밍: 대상 없음 ({place_above}↑ · 신규1차)"
        return
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[auto buy]",
                f"AI 고득점 진입 타이밍 ({len(targets)}종목 · {mode})",
                f"자동통과({place_above}점↑) 신규 1차 진입의 지금 타이밍을 OK/WAIT/SCALE로 봅니다.",
                "WAIT·SCALE이면 추격 매수를 늦추거나 배정만 줄입니다.",
            )
        )
    rows = []
    for c in targets:
        plan = c.plan or {}
        rows.append(
            {
                "code": c.code,
                "name": c.name,
                "score": c.score,
                "rr": round(float(plan.get("rr") or 0), 2),
                "low_reward": bool(plan.get("low_reward")),
                "stop": c.stop,
                "target": c.target,
                "atr_pct": round(float(c.atr_pct or 0), 2),
            }
        )
    prompt = (
        "당신은 단기 트레이더입니다. auto buy 고득점(게이트 자동통과) 신규 진입의 "
        "지금 타이밍을 판단하세요.\n"
        "action: OK / WAIT(추격·대기) / SCALE(배정 절반).\n"
        "WAIT는 상한가 근접·계획이 이미 목표에 닿은 심각한 경우만. "
        "손익비 낮음·과열만으로는 SCALE 또는 OK. WAIT여도 시스템이 ½로 집행할 수 있음.\n"
        "주문 문구 금지. rationale 40자. JSON 배열만.\n\n"
        f"[후보]\n{json.dumps(rows, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _TIMING_SCHEMA,
        },
    }
    try:
        payload_out, error = post_gemini(body, log_tag="auto-timing")
        if error:
            msg = f"고득점타이밍 SKIP — {error[:60]}"
            if is_quota_error(error):
                msg = f"고득점타이밍 SKIP — 한도 ({error[:40]})"
            result.timing_gate_summary = msg
            return
        text, err = extract_text(payload_out)
        if err:
            result.timing_gate_summary = f"고득점타이밍 SKIP — {err[:60]}"
            return
        data = json.loads(text or "[]")
    except Exception as exc:
        result.timing_gate_summary = f"고득점타이밍 오류 — {exc}"[:80]
        print(f"{LOG} timing: {exc}", flush=True)
        return

    ok = wait = scale = 0
    by = {c.code: c for c in targets}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        action = str(row.get("action") or "OK").upper()
        rationale = str(row.get("rationale") or "").strip()[:50]
        c = by.get(code)
        if c is None:
            continue
        c.timing_action = action
        if mode == "advisory":
            if action == "WAIT":
                wait += 1
            elif action == "SCALE":
                scale += 1
            else:
                ok += 1
            continue
        if action == "WAIT":
            # A9: 고득점 confirm WAIT → 전량 SKIP 대신 SCALE½ (과다 차단 완화)
            soften = bool(cfg.get("timing_wait_soften", True))
            if soften:
                scale += 1
                c.gemini_scale = min(c.gemini_scale, 0.5)
                note = f"AI 타이밍 WAIT→½ — {rationale}" if rationale else "AI 타이밍 WAIT→½"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            else:
                wait += 1
                c.skip = f"AI 타이밍 WAIT — {rationale or '추격 대기'}"
                c.qty = 0
        elif action == "SCALE":
            scale += 1
            c.gemini_scale = min(c.gemini_scale, 0.5)
            note = f"AI 타이밍 SCALE — {rationale}" if rationale else "AI 타이밍 SCALE"
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
        else:
            ok += 1
    tag = "advisory" if mode == "advisory" else "confirm"
    soft = " · WAIT→½" if mode == "confirm" and bool(cfg.get("timing_wait_soften", True)) else ""
    result.timing_gate_summary = (
        f"고득점타이밍 {tag}{soft} · {len(targets)}종목 → OK {ok} · SCALE {scale} · WAIT {wait}"
    )


def apply_scale_in_gate(
    result, cfg: dict, *, progress: Callable[[str], None] | None = None
) -> None:
    """추매(scale-in, adding) CONTINUE/HALF/HALT.

    confirm 모드에서 HALT 는 기본(scale_in_halt_soften) ½배정 + 완화 메시지로 처리한다.
    (하락 추세 관망 등 모델 사유로 전량 SKIP 되지 않게 — 분할 HALT 완화와 동일 정책)
    """
    mode = str(cfg.get("scale_in_gemini", "confirm") or "off").lower()
    if mode not in ("advisory", "confirm"):
        return
    halt_soften = bool(cfg.get("scale_in_halt_soften", True))
    targets = [c for c in result.ranked if not c.skip and c.adding]
    if not targets:
        result.scale_in_gate_summary = "추매게이트: 대상 없음"
        return
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[auto buy]",
                f"AI 추매 게이트 ({len(targets)}종목 · {mode})",
                "이미 보유 중인 종목의 추가 매수(추매)를 CONTINUE/HALF/HALT로 봅니다.",
                "물타기·감정적 평단 낮추기면 HALT 후보 — confirm에선 기본 ½ 완화합니다.",
            )
        )
    rows = []
    for c in targets:
        scale = c.scale_in
        rows.append(
            {
                "code": c.code,
                "name": c.name,
                "score": c.score,
                "held_qty": c.held_qty,
                "held_avg": c.held_avg,
                "scale_label": getattr(scale, "label", "") if scale else "",
                "scale_reason": getattr(scale, "reason", "") if scale else "",
                "return_bp": getattr(scale, "return_bp", None) if scale else None,
            }
        )
    prompt = (
        "당신은 리스크 매니저입니다. 이미 보유 중인 종목의 추가 매수(추매) 집행 여부를 판단하세요.\n"
        "물타기·감정적 평단 낮추기는 HALT. "
        "단순 하락 추세·기술적 반등 관망만으로는 HALF를 우선하고, "
        "테시스 붕괴·뚜렷한 악화에만 HALT를 쓰세요.\n"
        "action: CONTINUE / HALF / HALT. 주문 금지. rationale 40자. JSON 배열만.\n\n"
        f"[추매후보]\n{json.dumps(rows, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _SCALE_IN_SCHEMA,
        },
    }
    try:
        payload_out, error = post_gemini(body, log_tag="auto-scale-in")
        if error:
            msg = f"추매게이트 SKIP — {error[:60]}"
            if is_quota_error(error):
                msg = f"추매게이트 SKIP — 한도 ({error[:40]})"
            result.scale_in_gate_summary = msg
            return
        text, err = extract_text(payload_out)
        if err:
            result.scale_in_gate_summary = f"추매게이트 SKIP — {err[:60]}"
            return
        data = json.loads(text or "[]")
    except Exception as exc:
        result.scale_in_gate_summary = f"추매게이트 오류 — {exc}"[:80]
        print(f"{LOG} scale-in: {exc}", flush=True)
        return

    cont = half = halt = halt_to_half = 0
    by = {c.code: c for c in targets}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        action = str(row.get("action") or "CONTINUE").upper()
        rationale = str(row.get("rationale") or "").strip()[:50]
        c = by.get(code)
        if c is None:
            continue
        c.scale_in_action = action
        if mode == "advisory":
            if action == "HALT":
                halt += 1
            elif action == "HALF":
                half += 1
            else:
                cont += 1
            continue
        if action == "HALT":
            if halt_soften:
                halt_to_half += 1
                c.gemini_scale = min(float(getattr(c, "gemini_scale", 1.0) or 1.0), 0.5)
                note = (
                    f"AI 추매 HALT→½ — {rationale}"
                    if rationale
                    else "AI 추매 HALT→½"
                )
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
                c.scale_in_action = "HALT→HALF"
            else:
                halt += 1
                c.skip = f"AI 추매 HALT — {rationale or '추매 중단'}"
                c.qty = 0
        elif action == "HALF":
            half += 1
            c.gemini_scale = min(float(getattr(c, "gemini_scale", 1.0) or 1.0), 0.5)
            note = f"AI 추매 HALF — {rationale}" if rationale else "AI 추매 HALF"
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
        else:
            cont += 1
    tag = "advisory" if mode == "advisory" else "confirm"
    bits = [
        f"추매게이트 {tag} · {len(targets)}종목 → CONTINUE {cont} · HALF {half} · HALT {halt}"
    ]
    if halt_to_half:
        bits.append(f"HALT→½ {halt_to_half}")
    result.scale_in_gate_summary = " · ".join(bits)


def rank_sell_pending(pending: list, *, progress: Callable[[str], None] | None = None) -> list:
    """매도 승인 대기 긴급도 재정렬. fail-open = 원본 순서."""
    from utils.settings import get_auto_sell_settings

    cfg = get_auto_sell_settings()
    mode = str(cfg.get("sell_rank", "advisory") or "off").lower()
    if mode != "advisory" or len(pending) < 2:
        return list(pending)
    if progress:
        progress(f"[auto sell] AI 매도 우선순위 ({len(pending)}건)")
    rows = []
    for p in pending:
        pnl = ((p.price / p.avg_price) - 1.0) * 100 if p.avg_price else 0.0
        rows.append(
            {
                "code": p.code,
                "name": p.name,
                "qty": p.qty,
                "held": p.held_qty,
                "score": p.score,
                "sell_type": p.sell_type,
                "pnl_pct": round(pnl, 2),
                "full": bool(p.full),
                "kind": p.kind or "score",
            }
        )
    prompt = (
        "당신은 포트폴리오 매니저입니다. auto sell 승인 대기 목록을 "
        "자본 보호·기회비용 기준으로 실행 우선순위(priority 1=최우선)를 매기세요.\n"
        "주문 지시 금지. rationale 40자. JSON 배열만.\n\n"
        f"[대기]\n{json.dumps(rows, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _SELL_RANK_SCHEMA,
        },
    }
    try:
        payload_out, error = post_gemini(body, log_tag="auto-sell-rank")
        if error:
            print(f"{LOG} sell-rank SKIP: {error}", flush=True)
            return list(pending)
        text, err = extract_text(payload_out)
        if err:
            print(f"{LOG} sell-rank SKIP: {err}", flush=True)
            return list(pending)
        data = json.loads(text or "[]")
    except Exception as exc:
        print(f"{LOG} sell-rank: {exc}", flush=True)
        return list(pending)

    prio: dict[str, tuple[int, str]] = {}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        if not code:
            continue
        try:
            pr = int(row.get("priority") or 99)
        except (TypeError, ValueError):
            pr = 99
        prio[code] = (pr, str(row.get("rationale") or "").strip()[:40])
    ranked = sorted(pending, key=lambda p: (prio.get(p.code, (99, ""))[0], -int(p.score or 0)))
    for p in ranked:
        note = prio.get(p.code, (None, ""))[1]
        if note:
            p.rank_note = note
    return ranked


def enrich_auto_buy_gemini(
    result, portfolio, cfg: dict, *, progress: Callable[[str], None] | None = None
) -> None:
    """G2 이후 AG2–AG5. 예외는 삼키고 요약만."""
    try:
        apply_tranche_gemini_gate(result, cfg, progress=progress)
    except Exception as exc:
        result.tranche_gate_summary = f"분할회차 오류 — {exc}"[:80]
        print(f"{LOG} tranche: {exc}", flush=True)
    try:
        apply_buy_timing_gate(result, cfg, progress=progress)
    except Exception as exc:
        result.timing_gate_summary = f"고득점타이밍 오류 — {exc}"[:80]
        print(f"{LOG} timing: {exc}", flush=True)
    try:
        apply_scale_in_gate(result, cfg, progress=progress)
    except Exception as exc:
        result.scale_in_gate_summary = f"추매게이트 오류 — {exc}"[:80]
        print(f"{LOG} scale-in: {exc}", flush=True)
    try:
        apply_buy_basket_gate(result, portfolio, cfg, progress=progress)
    except Exception as exc:
        result.basket_gate_summary = f"바스켓게이트 오류 — {exc}"[:80]
        print(f"{LOG} basket: {exc}", flush=True)
