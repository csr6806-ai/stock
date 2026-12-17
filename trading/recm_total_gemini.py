"""recmtotal Gemini 고도화 — CIO·바스켓·구성비판 + 타이밍·보유충돌·계획RR.

주문 없음. 표시·소프트 재순위·setweight 권고 문구만.
"""

from __future__ import annotations

import json
from collections import Counter

from trading.expert_review import SIDE_BUY, ReviewItem, ReviewResult, review_orders
from utils.gemini import extract_text, is_quota_error, last_model_used, post_gemini

LOG = "[recmtotal-gemini]"

_BASKET_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "concentration": {"type": "STRING"},
        "weight_conflict": {"type": "STRING"},
        "suggest_setweight": {"type": "STRING"},
        "bullets": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["concentration", "weight_conflict", "suggest_setweight", "bullets"],
}

_CRITIQUE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "action": {"type": "STRING", "enum": ["keep", "promote", "demote"]},
            "missed_winner_risk": {"type": "STRING"},
            "rationale": {"type": "STRING"},
        },
        "required": ["code", "action", "rationale"],
    },
}


def apply_recm_cio(result, *, progress=None) -> ReviewResult | None:
    """상위 cio_top_n CIO 검토. advisory 주석 · rerank 표시 순위."""
    from utils.settings import get_auto_buy_settings, get_recmtotal_settings

    cfg = get_recmtotal_settings()
    mode = str(cfg.get("gemini_cio", "advisory") or "off").lower()
    if mode not in ("advisory", "rerank"):
        return None
    top_n = max(1, int(cfg.get("cio_top_n", 5)))
    min_score = get_auto_buy_settings()["min_score"]
    ranked = list(result.ranked[:top_n])
    if not ranked:
        return None
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[recmtotal]",
                f"AI CIO 2차 검토 중 ({len(ranked)}종목 · {mode})",
                "규칙 총점 상위 종목을 AI가 APPROVE/CAUTION/REJECT로 한 번 더 봅니다.",
                "advisory는 주석만, rerank면 표시 순서를 바꿔 이후 매수 우선순위에 반영합니다.",
            )
        )
    items = []
    for i in ranked:
        br = i.score_breakdown()
        items.append(
            ReviewItem(
                key=i.chart.code,
                label=f"{i.chart.name}({i.chart.code})",
                side=SIDE_BUY,
                order=f"총점 {i.total} · {'auto buy 후보' if i.total >= min_score else '관찰'}",
                evidence=[
                    f"총점 {i.total} (하한 {min_score})",
                    f"수급{br.supply_100} · 차트{br.chart_100} · 환경·재료{br.aux_100}",
                ],
            )
        )
    review = review_orders(items, context="recmtotal · 조건검색 숏리스트 CIO")
    result.cio_review = review
    notes: dict[str, str] = {}
    if review.skipped:
        result.cio_notes = notes
        result.cio_summary = f"CIO SKIP — {review.skipped}"
        return review
    for code, v in review.verdicts.items():
        notes[code] = f"{v.verdict} ({v.confidence}%) — {v.summary}"
    result.cio_notes = notes
    if mode == "rerank" and review.verdicts:
        order = {"APPROVE": 0, "CAUTION": 1, "REJECT": 2}
        head = ranked
        tail = list(result.ranked[top_n:])
        head.sort(
            key=lambda i: (
                order.get(
                    (review.verdicts[i.chart.code].verdict if i.chart.code in review.verdicts else ""),
                    1,
                ),
                -i.total,
            )
        )
        result.ranked = head + tail
        result.cio_summary = f"CIO rerank · 상위 {len(ranked)}종목 재배치"
    else:
        n_a = sum(1 for v in review.verdicts.values() if v.verdict == "APPROVE")
        n_c = sum(1 for v in review.verdicts.values() if v.verdict == "CAUTION")
        n_r = sum(1 for v in review.verdicts.values() if v.verdict == "REJECT")
        result.cio_summary = f"CIO advisory · APPROVE {n_a} · CAUTION {n_c} · REJECT {n_r}"
    return review


def _sector_of(item) -> str:
    fit = getattr(item.chart, "sector_fit", None)
    if fit is None:
        return ""
    sec = getattr(fit, "sector", None)
    if sec is not None:
        return str(getattr(sec, "name", None) or getattr(sec, "code", "") or "")
    return str(getattr(fit, "kind", "") or "")


def apply_recm_basket(result, *, progress=None) -> list[str]:
    """상위 바스켓 테마 집중·시황 vs 가중치 충돌 조언. 반환 = TG 줄."""
    from trading.total_score import weights_text
    from utils.settings import get_recmtotal_settings

    cfg = get_recmtotal_settings()
    if not cfg.get("basket_advisory", True):
        result.basket_lines = []
        return []
    top_n = max(1, int(cfg.get("cio_top_n", 5)))
    warn_pct = float(cfg.get("concentration_warn_pct", 40))
    ranked = list(result.ranked[:top_n])
    if len(ranked) < 2:
        result.basket_lines = []
        return []
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[recmtotal]",
                f"AI 바스켓 조언 중 (상위 {len(ranked)}종목)",
                "상위 후보의 섹터·테마 쏠림과 시황 대비 가중치 충돌을 점검합니다.",
                "주문은 하지 않고, 집중 과다 시 경고·setweight 힌트만 남깁니다.",
            )
        )

    sectors = [_sector_of(i) or "미분류" for i in ranked]
    counts = Counter(sectors)
    top_sec, top_cnt = counts.most_common(1)[0]
    conc_pct = top_cnt / len(ranked) * 100
    # 규칙 기반 1줄 + Gemini 보강
    rule_lines: list[str] = []
    if conc_pct >= warn_pct:
        rule_lines.append(f"섹터 집중: {top_sec} {top_cnt}/{len(ranked)} ({conc_pct:.0f}% ≥ {warn_pct:g}%)")

    payload = {
        "weights": weights_text(),
        "regimes": {k: f"{v.state}({v.score:+d})" for k, v in (result.regimes or {}).items()},
        "top": [
            {
                "code": i.chart.code,
                "name": i.chart.name,
                "total": i.total,
                "sector": _sector_of(i) or "미분류",
                "supply": i.score_breakdown().supply_100,
                "chart": i.score_breakdown().chart_100,
            }
            for i in ranked
        ],
        "concentration_warn_pct": warn_pct,
    }
    prompt = (
        "당신은 한국 주식 포트폴리오 리스크 애널리스트입니다. recmtotal 상위 숏리스트 JSON을 보고 "
        "테마/섹터 집중과 현재 점수 가중치(weights)·시황(regimes) 충돌을 지적하세요.\n"
        "주문·종목 신규 추천 금지. suggest_setweight 는 setweight 명령용 힌트 한 줄(없으면 빈 문자열).\n"
        "bullets 최대 3개, 각 80자, 한국어, 이모지 없음.\n"
        "반드시 JSON 객체로만 답하세요.\n\n"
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
        payload_out, error = post_gemini(body, log_tag="recmtotal-basket")
        if error:
            lines.append(f"바스켓 SKIP — {error[:60]}")
        else:
            text, err = extract_text(payload_out)
            if err:
                lines.append(f"바스켓 SKIP — {err[:60]}")
            else:
                data = json.loads(text or "{}")
                for key, label in (
                    ("concentration", "집중"),
                    ("weight_conflict", "가중충돌"),
                    ("suggest_setweight", "가중권고"),
                ):
                    val = str(data.get(key) or "").strip()
                    if val:
                        lines.append(f"{label}: {val[:100]}")
                for b in (data.get("bullets") or [])[:3]:
                    t = str(b).strip()
                    if t:
                        lines.append(t[:100])
                if last_model_used():
                    lines.append(f"model {last_model_used()}")
    except Exception as exc:
        lines.append(f"바스켓 오류 — {exc}"[:80])
        print(f"{LOG} basket: {exc}", flush=True)

    result.basket_lines = lines
    return lines


def apply_recm_critique(result, *, progress=None) -> str:
    """경계 점수대 구성항목 비판 · advisory/rerank."""
    from utils.settings import get_auto_buy_settings, get_recmtotal_settings

    cfg = get_recmtotal_settings()
    mode = str(cfg.get("component_critique", "advisory") or "off").lower()
    if mode not in ("advisory", "rerank"):
        result.critique_summary = ""
        result.critique_notes = {}
        return ""
    min_score = get_auto_buy_settings()["min_score"]
    band = max(0, int(cfg.get("border_band", 5)))
    extra_n = max(0, int(cfg.get("critique_extra_n", 5)))
    top_n = max(1, int(cfg.get("cio_top_n", 5)))
    lo, hi = min_score - band, min_score + band
    # 경계 밴드 종목 + top_n 밖 extra
    candidates = []
    seen: set[str] = set()
    for i in result.ranked:
        code = i.chart.code
        if code in seen:
            continue
        in_band = lo <= i.total <= hi
        rank = next((r for r, x in enumerate(result.ranked, 1) if x.chart.code == code), 999)
        if in_band or (top_n < rank <= top_n + extra_n):
            candidates.append(i)
            seen.add(code)
        if len(candidates) >= top_n + extra_n:
            break
    if not candidates:
        result.critique_summary = "구성비판: 경계 대상 없음"
        result.critique_notes = {}
        return result.critique_summary
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[recmtotal]",
                f"AI 구성항목 비판 중 ({len(candidates)}종목 · {mode})",
                "매수 하한 근처 점수대 종목의 수급·차트·가드 구성이 왜곡됐는지 따집니다.",
                "promote/demote 권고로 ‘아슬아슬한 통과’ 후보를 가려냅니다.",
            )
        )

    rows = []
    for i in candidates:
        br = i.score_breakdown()
        rows.append(
            {
                "code": i.chart.code,
                "name": i.chart.name,
                "total": i.total,
                "supply": br.supply_100,
                "chart": br.chart_100,
                "aux": br.aux_100,
                "guard": br.guard_applied,
                "news": i.news_pts,
            }
        )
    prompt = (
        f"당신은 퀀트 애널리스트입니다. recmtotal 경계 점수({lo}~{hi}, 매수하한 {min_score}) 종목을 비판하세요.\n"
        "수급 편향·차트 약세·가드 등을 보고 action=keep|promote|demote 와 rationale(40자)을 주세요.\n"
        "주문 금지. JSON 배열만.\n\n"
        f"[종목]\n{json.dumps(rows, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _CRITIQUE_SCHEMA,
        },
    }
    notes: dict[str, str] = {}
    try:
        payload_out, error = post_gemini(body, log_tag="recmtotal-critique")
        if error:
            msg = f"구성비판 SKIP — {error[:60]}"
            if is_quota_error(error):
                msg = f"구성비판 SKIP — 한도 ({error[:40]})"
            result.critique_summary = msg
            result.critique_notes = {}
            return msg
        text, err = extract_text(payload_out)
        if err:
            result.critique_summary = f"구성비판 SKIP — {err[:60]}"
            result.critique_notes = {}
            return result.critique_summary
        data = json.loads(text or "[]")
    except Exception as exc:
        result.critique_summary = f"구성비판 오류 — {exc}"[:80]
        result.critique_notes = {}
        return result.critique_summary

    promote: list[str] = []
    demote: list[str] = []
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        action = str(row.get("action") or "keep").lower()
        rationale = str(row.get("rationale") or "").strip()[:60]
        risk = str(row.get("missed_winner_risk") or "").strip()[:40]
        if not code:
            continue
        note = f"{action}"
        if rationale:
            note += f" — {rationale}"
        if risk:
            note += f" · 놓칠위험:{risk}"
        notes[code] = note
        if action == "promote":
            promote.append(code)
        elif action == "demote":
            demote.append(code)

    result.critique_notes = notes
    if mode == "rerank" and notes:
        # promote 앞으로, demote 뒤로 (표시용 soft)
        head = list(result.ranked[: top_n + extra_n])
        tail = list(result.ranked[top_n + extra_n :])
        order = {c: 0 if c in promote else (2 if c in demote else 1) for c in notes}
        head.sort(key=lambda i: (order.get(i.chart.code, 1), -i.total))
        result.ranked = head + tail
        summary = f"구성비판 rerank · promote {len(promote)} · demote {len(demote)}"
    else:
        summary = f"구성비판 advisory · 대상 {len(notes)} · promote {len(promote)} · demote {len(demote)}"
    result.critique_summary = summary
    return summary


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

_BOOK_SCHEMA = {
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

_PLAN_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "code": {"type": "STRING"},
            "verdict": {"type": "STRING", "enum": ["PASS", "WEAK_RR", "INVALID"]},
            "rationale": {"type": "STRING"},
            "suggest": {"type": "STRING"},
        },
        "required": ["code", "verdict", "rationale"],
    },
}


def apply_entry_timing(result, *, progress=None) -> str:
    """상위 N 진입 타이밍 OK/WAIT/SCALE."""
    from utils.settings import get_recmtotal_settings

    cfg = get_recmtotal_settings()
    mode = str(cfg.get("entry_timing", "advisory") or "off").lower()
    if mode not in ("advisory", "rerank"):
        result.timing_notes = {}
        result.timing_summary = ""
        return ""
    top_n = max(1, int(cfg.get("timing_top_n", cfg.get("cio_top_n", 5))))
    ranked = list(result.ranked[:top_n])
    if not ranked:
        result.timing_notes = {}
        result.timing_summary = "타이밍: 대상 없음"
        return result.timing_summary
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[recmtotal]",
                f"AI 진입 타이밍 ({len(ranked)}종목 · {mode})",
                "지금 사도 되는지 OK/WAIT/SCALE로 봅니다 (이격·과열·계획 대비).",
                "WAIT면 추격 진입을 늦추고, SCALE이면 배정만 줄이는 쪽 힌트입니다.",
            )
        )
    rows = []
    for i in ranked:
        m = getattr(i.chart, "metrics", None) or {}
        plan = getattr(i.chart, "plan", None) or {}
        rows.append(
            {
                "code": i.chart.code,
                "name": i.chart.name,
                "total": i.total,
                "gap_ma20": round(float(m.get("gap_ma20") or 0), 2),
                "plan_entry": plan.get("entry"),
                "plan_rr": round(float(plan.get("rr") or 0), 2),
                "low_reward": bool(plan.get("low_reward")),
                "overheat": int(getattr(i.chart, "plan_adjust", 0) or 0),
            }
        )
    prompt = (
        "당신은 단기 트레이더입니다. recmtotal 상위 종목의 지금 진입 타이밍을 판단하세요.\n"
        "action: OK(즉시 관찰·매수 가능) / WAIT(추격·이격 과열·대기) / SCALE(분할·축소만).\n"
        "주문 금지. rationale 40자. JSON 배열만.\n\n"
        f"[종목]\n{json.dumps(rows, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _TIMING_SCHEMA,
        },
    }
    notes: dict[str, str] = {}
    try:
        out, error = post_gemini(body, log_tag="recmtotal-timing")
        if error:
            msg = f"타이밍 SKIP — {error[:60]}"
            if is_quota_error(error):
                msg = f"타이밍 SKIP — 한도 ({error[:40]})"
            result.timing_summary = msg
            result.timing_notes = {}
            return msg
        text, err = extract_text(out)
        if err:
            result.timing_summary = f"타이밍 SKIP — {err[:60]}"
            result.timing_notes = {}
            return result.timing_summary
        data = json.loads(text or "[]")
    except Exception as exc:
        result.timing_summary = f"타이밍 오류 — {exc}"[:80]
        result.timing_notes = {}
        print(f"{LOG} timing: {exc}", flush=True)
        return result.timing_summary

    wait_codes: list[str] = []
    ok = scale = wait = 0
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        action = str(row.get("action") or "OK").upper()
        rationale = str(row.get("rationale") or "").strip()[:50]
        if not code:
            continue
        notes[code] = f"{action} — {rationale}" if rationale else action
        if action == "WAIT":
            wait += 1
            wait_codes.append(code)
        elif action == "SCALE":
            scale += 1
        else:
            ok += 1
    result.timing_notes = notes
    if mode == "rerank" and wait_codes:
        head = list(result.ranked[:top_n])
        tail = list(result.ranked[top_n:])
        head.sort(key=lambda i: (0 if i.chart.code not in wait_codes else 1, -i.total))
        result.ranked = head + tail
        summary = f"타이밍 rerank · OK {ok} · SCALE {scale} · WAIT {wait}"
    else:
        summary = f"타이밍 advisory · OK {ok} · SCALE {scale} · WAIT {wait}"
    result.timing_summary = summary
    return summary


def apply_book_conflict(result, host: str | None = None, *, progress=None) -> list[str]:
    """숏리스트 vs 키움 실보유 섹터·종목 충돌 조언."""
    from utils.settings import get_recmtotal_settings

    cfg = get_recmtotal_settings()
    mode = str(cfg.get("book_conflict", "advisory") or "off").lower()
    if mode != "advisory":
        result.book_conflict_lines = []
        result.book_notes = {}
        return []
    top_n = max(1, int(cfg.get("cio_top_n", 5)))
    ranked = list(result.ranked[:top_n])
    if not ranked:
        result.book_conflict_lines = []
        result.book_notes = {}
        return []

    held_rows: list[dict] = []
    held_sectors: list[str] = []
    try:
        if not host:
            from utils import session

            host = session.get_host_url()
        if host:
            from trading.portfolio_manager import get_portfolio, stock_sector

            pf = get_portfolio(host, refresh=False)
            for code, pos in pf.positions.items():
                sec = stock_sector(code) or "미분류"
                held_sectors.append(sec)
                held_rows.append(
                    {
                        "code": code,
                        "name": pos.name or code,
                        "sector": sec,
                        "value": round(pos.evaluation),
                    }
                )
    except Exception as exc:
        result.book_conflict_lines = [f"보유충돌 SKIP — 잔고 ({exc})"[:60]]
        result.book_notes = {}
        return result.book_conflict_lines

    if not held_rows:
        result.book_conflict_lines = ["보유충돌: 실보유 없음 (또는 미로그인)"]
        result.book_notes = {}
        return result.book_conflict_lines

    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[recmtotal]",
                f"AI 실보유 충돌 검토 (후보 {len(ranked)} · 보유 {len(held_rows)})",
                "추천 후보와 계좌 실보유의 종목·섹터 중복을 대조합니다.",
                "겹치면 scale_half/skip 권고로 쏠림·중복 매수를 줄입니다.",
            )
        )
    payload = {
        "held": held_rows[:20],
        "candidates": [
            {
                "code": i.chart.code,
                "name": i.chart.name,
                "total": i.total,
                "sector": _sector_of(i) or "미분류",
                "held_already": any(h["code"] == i.chart.code for h in held_rows),
            }
            for i in ranked
        ],
    }
    prompt = (
        "당신은 포트폴리오 리스크 매니저입니다. 키움 실보유와 recmtotal 추천 후보의 "
        "종목·섹터 중복을 지적하세요.\n"
        "후보 code 에 action=keep|scale_half|skip · rationale 40자. 주문·신규종목 추천 금지. JSON 배열만.\n\n"
        f"[데이터]\n{json.dumps(payload, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _BOOK_SCHEMA,
        },
    }
    lines: list[str] = []
    notes: dict[str, str] = {}
    try:
        out, error = post_gemini(body, log_tag="recmtotal-book")
        if error:
            lines.append(f"보유충돌 SKIP — {error[:60]}")
            result.book_conflict_lines = lines
            result.book_notes = {}
            return lines
        text, err = extract_text(out)
        if err:
            lines.append(f"보유충돌 SKIP — {err[:60]}")
            result.book_conflict_lines = lines
            result.book_notes = {}
            return lines
        data = json.loads(text or "[]")
    except Exception as exc:
        lines.append(f"보유충돌 오류 — {exc}"[:60])
        result.book_conflict_lines = lines
        result.book_notes = {}
        print(f"{LOG} book: {exc}", flush=True)
        return lines

    name_by = {i.chart.code: i.chart.name for i in ranked}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        action = str(row.get("action") or "keep").lower()
        rationale = str(row.get("rationale") or "").strip()[:50]
        if not code:
            continue
        notes[code] = f"{action} — {rationale}" if rationale else action
        name = name_by.get(code, code)
        lines.append(f"{name}({code}): {action} — {rationale}"[:100])
    if last_model_used() and lines:
        lines.append(f"model {last_model_used()}")
    result.book_notes = notes
    result.book_conflict_lines = lines[:8]
    return result.book_conflict_lines


def apply_plan_rr(result, *, progress=None) -> str:
    """상위 매매계획 손익비·무효화 비판."""
    from utils.settings import get_recmtotal_settings

    cfg = get_recmtotal_settings()
    mode = str(cfg.get("plan_rr", "advisory") or "off").lower()
    if mode != "advisory":
        result.plan_notes = {}
        result.plan_summary = ""
        return ""
    top_n = max(1, int(cfg.get("plan_top_n", 3)))
    ranked = list(result.ranked[:top_n])
    if not ranked:
        result.plan_notes = {}
        result.plan_summary = "계획RR: 대상 없음"
        return result.plan_summary
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[recmtotal]",
                f"AI 매매계획 RR ({len(ranked)}종목)",
                "진입·손절·목표 손익비(RR)가 현실적인지 PASS/WEAK_RR/INVALID로 비판합니다.",
                "약한 계획은 이후 진입 필터·배정에서 경계 신호로 쓰입니다.",
            )
        )
    rows = []
    for i in ranked:
        plan = getattr(i.chart, "plan", None) or {}
        rows.append(
            {
                "code": i.chart.code,
                "name": i.chart.name,
                "total": i.total,
                "entry": plan.get("entry"),
                "stop": plan.get("stop"),
                "target": plan.get("target"),
                "rr": round(float(plan.get("rr") or 0), 2),
                "low_reward": bool(plan.get("low_reward")),
                "stop_pct": plan.get("stop_pct"),
                "target_pct": plan.get("target_pct"),
            }
        )
    prompt = (
        "당신은 트레이딩 코치입니다. recmtotal 상위 종목의 매매계획(진입·손절·목표·RR)을 비판하세요.\n"
        "verdict: PASS / WEAK_RR(손익비 빈약) / INVALID(손절·목표 비현실).\n"
        "suggest 한 줄(없으면 빈 문자열). 주문 금지. JSON 배열만.\n\n"
        f"[계획]\n{json.dumps(rows, ensure_ascii=False)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": _PLAN_SCHEMA,
        },
    }
    notes: dict[str, str] = {}
    try:
        out, error = post_gemini(body, log_tag="recmtotal-plan")
        if error:
            msg = f"계획RR SKIP — {error[:60]}"
            result.plan_summary = msg
            result.plan_notes = {}
            return msg
        text, err = extract_text(out)
        if err:
            result.plan_summary = f"계획RR SKIP — {err[:60]}"
            result.plan_notes = {}
            return result.plan_summary
        data = json.loads(text or "[]")
    except Exception as exc:
        result.plan_summary = f"계획RR 오류 — {exc}"[:80]
        result.plan_notes = {}
        print(f"{LOG} plan: {exc}", flush=True)
        return result.plan_summary

    n_pass = n_weak = n_inv = 0
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        verdict = str(row.get("verdict") or "PASS").upper()
        rationale = str(row.get("rationale") or "").strip()[:50]
        suggest = str(row.get("suggest") or "").strip()[:40]
        if not code:
            continue
        note = f"{verdict} — {rationale}" if rationale else verdict
        if suggest:
            note += f" · {suggest}"
        notes[code] = note
        if verdict == "WEAK_RR":
            n_weak += 1
        elif verdict == "INVALID":
            n_inv += 1
        else:
            n_pass += 1
    result.plan_notes = notes
    result.plan_summary = f"계획RR advisory · PASS {n_pass} · WEAK {n_weak} · INVALID {n_inv}"
    return result.plan_summary


def enrich_recmtotal(result, *, progress=None, host: str | None = None) -> None:
    """run_total 정렬 후 Gemini 보강 (실패해도 본점수 유지). RT1–3 + RT4–6.

    CIO(순위 영향 가능) → 순위 불변 단계(바스켓·보유충돌·계획RR) 병렬 →
    구성비판·타이밍(rerank 가능) 순차. Gemini 질의 내용은 동일하고 대기만 겹칩니다.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from typing import Callable

    try:
        apply_recm_cio(result, progress=progress)
    except Exception as exc:
        result.cio_summary = f"CIO 오류 — {exc}"[:80]
        print(f"{LOG} cio: {exc}", flush=True)

    # 순위표만 읽고 각자 필드에 쓰는 단계 — 판정 품질 동일, 벽시계만 단축
    parallel_jobs: list[tuple[str, Callable[[], None]]] = [
        ("basket", lambda: apply_recm_basket(result, progress=progress)),
        ("book", lambda: apply_book_conflict(result, host, progress=progress)),
        ("plan", lambda: apply_plan_rr(result, progress=progress)),
    ]

    def _run_named(name: str, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as exc:
            if name == "basket":
                result.basket_lines = [f"바스켓 오류 — {exc}"[:80]]
            elif name == "book":
                result.book_conflict_lines = [f"보유충돌 오류 — {exc}"[:80]]
            elif name == "plan":
                result.plan_summary = f"계획RR 오류 — {exc}"[:80]
            print(f"{LOG} {name}: {exc}", flush=True)

    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(_run_named, n, fn) for n, fn in parallel_jobs]
        for fut in as_completed(futs):
            fut.result()

    # rerank 가능 단계는 순위 경합을 피하려고 순차 유지
    try:
        apply_recm_critique(result, progress=progress)
    except Exception as exc:
        result.critique_summary = f"구성비판 오류 — {exc}"[:80]
        print(f"{LOG} critique: {exc}", flush=True)
    try:
        apply_entry_timing(result, progress=progress)
    except Exception as exc:
        result.timing_summary = f"타이밍 오류 — {exc}"[:80]
        print(f"{LOG} timing: {exc}", flush=True)
