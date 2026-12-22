"""종합 추천·watch 종목 리포트 — 이모지 없는 전문 트레이딩 봇 서식.

카테고리 4단 + ==================== 구분선.
총점 산출은 [종합 점수 요약]에만 두고, 수급·차트·섹터는 각각 한 번만 출력.
watch 컨텍스트에서는 미보유 '실잔고: 신규 매수' 줄을 출력하지 않는다.
"""

from __future__ import annotations

from trading.recm_scoring import CHART_ITEMS
from trading.smart_score import BASE_SCORE, NEUTRAL_MIN, POSITIVE_MIN, SmartScore
from trading.total_score import CORE_GUARD
from trading.watch_action import advise_watch_action
from utils.tg_format import bold, esc, fold, italic

SEP = "===================="


def section_title(num: int | str, title: str) -> list[str]:
    """구분선 + [N] 제목 + 구분선."""
    label = f"[{num}] {title}" if num != "" else f"[{title}]"
    return [SEP, label, SEP]


def format_fill_alert(
    *,
    title: str,
    name: str,
    code: str,
    price: int | float,
    qty: int,
    side: str = "buy",
    currency: str = "KRW",
    extras: list[str] | None = None,
    reason_lines: list[str] | None = None,
) -> str:
    """자동 매수/매도 체결 알림 템플릿."""
    total = float(price) * qty
    unit = _money(price, currency=currency)
    amount = _money(total, currency=currency)
    side_kr = "매수" if side == "buy" else "매도"
    lines = [
        *section_title(1, title),
        f"* 종목: {name} ({code})",
        f"* 체결 단가: {unit}",
        f"* 체결 수량: {qty:,}주",
        f"* 총 {side_kr} 금액: {amount}",
    ]
    if extras:
        lines += [f"* {x}" for x in extras]
    if reason_lines:
        lines += [SEP, f"[{side_kr} 근거 요약]", *[f"* {x}" if not x.startswith(("*", "-", ">")) else x for x in reason_lines]]
    return "\n".join(lines)


# 수급 영역 묶음 (템플릿 번호 체계)
_SUPPLY_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("주포 포지션", ("leader",)),
    ("외인/기관", ("smart",)),
    ("수급 주체", ("detail",)),
    ("프로그램", ("program",)),
    ("공매도/대차", ("short", "lending")),
    ("기타", ("foreign", "retail", "credit")),
)

_SECTOR_KIND_PLAIN = {
    "mega": "주도 테마 랠리 (Mega)",
    "normal": "일반 테마 동조",
    "leader": "나홀로 대장주",
    "fake": "거래량 없는 엇박자 (Fake)",
}


def _money(value: float | int, *, currency: str = "KRW") -> str:
    if currency == "USD":
        return f"${float(value):,.2f}"
    return f"{int(round(float(value))):,}원"


def _verdict_text(total: int, *, news_blocked: bool = False) -> str:
    """판정 한 줄 (이모지 없음)."""
    if news_blocked:
        return "치명적 악재 차단, 추천·매수 제외"
    if total >= POSITIVE_MIN:
        return f"매수 긍정적 구간 {POSITIVE_MIN}↑, 신규·추매 검토"
    if total >= NEUTRAL_MIN:
        return f"관망 구간 {NEUTRAL_MIN}~{POSITIVE_MIN - 1}, 신규·추매 대기"
    if total >= 30:
        return f"주의 구간 30~{NEUTRAL_MIN - 1}, 비중 축소 검토"
    return "위험 구간 30 미만, 청산 검토"


def _action_plain(total: int, *, news_blocked: bool = False) -> str:
    act = advise_watch_action(total, news_blocked=news_blocked)
    return {
        "add": "추매",
        "hold": "보유(관망)",
        "partial_sell": "부분매도 1/3",
        "full_sell": "전량매도",
    }.get(act.kind, act.kind)


def _sector_plain_label(fit) -> str:
    if fit.kind in _SECTOR_KIND_PLAIN:
        return _SECTOR_KIND_PLAIN[fit.kind]
    trend = {"up": "업종 상승", "down": "업종 하락", "flat": "업종 보합"}.get(fit.sector.trend, "업종")
    return trend


def _supply_calc_header(sd: SmartScore) -> str:
    pos = sum(f.points for f in sd.positives)
    neg = -sum(f.points for f in sd.negatives)
    raw = BASE_SCORE + pos - neg
    head = f"종합 {sd.total}점 (기본 {BASE_SCORE} + 가점 {pos} - 감점 {neg}"
    if raw != sd.total:
        head += f" = {raw} → {'하한 0' if raw < 0 else '상한 100'} 적용"
    return head + ")"


def _factor_brief(factors: list, *, limit: int = 3) -> str:
    ranked = sorted(factors, key=lambda f: (-abs(f.points), -f.points))
    parts = []
    for f in ranked[:limit]:
        text = f.text
        if len(text) > 80:
            text = text[:77] + "..."
        parts.append(text)
    return ", ".join(parts) if parts else "특이사항 없음"


def _supply_section_lines(sd: SmartScore) -> list[str]:
    """수급 상세 — 영역별 1줄, 계산식은 헤더에만."""
    lines = [f"[수급 상세 분석: {_supply_calc_header(sd)}]"]
    n = 0
    for title, keys in _SUPPLY_GROUPS:
        pts = sum(sd.points(k) for k in keys)
        factors = [f for f in sd.factors if f.category in keys]
        # 데이터 없는 그룹은 기타에서만 스킵 / 제로면 기타·신용 등만 표시
        if not factors and pts == 0 and title != "기타":
            # 섹션 available=False 인 경우도 생략
            secs = [s for s in sd.sections if s.key in keys]
            if secs and all(not s.available for s in secs):
                continue
            if title in ("프로그램", "공매도/대차", "수급 주체") and not factors:
                continue
        n += 1
        brief = _factor_brief(factors)
        if title == "기타" and not factors and pts == 0:
            lines.append(f"{n}. {title}: 신용·외국인 지분 특이사항 없음(+0)")
        else:
            lines.append(f"{n}. {title} ({pts:+d}): {brief}")
    if sd.missing:
        lines.append(f"* 미조회(중립 0): {', '.join(sd.missing)}")
    return lines


def _weight_pct(w: float) -> str:
    """가중치 표시 — Guard 재배분으로 생긴 소수점(2.5%·58.4%)은 한 자리까지."""
    pct = w * 100
    return f"{pct:.0f}%" if abs(pct - round(pct)) < 0.05 else f"{pct:.1f}%"


def _score_summary_lines(item, br) -> list[str]:
    """종합 점수 요약 — 수급·차트 + 나머지 4개(섹터·시황·유동성·재료)를 '환경·재료' 한 줄로."""
    lines = ["[종합 점수 요약]"]
    base = br.base_weights
    guard = f" = 기본 {_weight_pct(base['supply'])} + 섹터 방어 재배분" if br.guard_applied else ""
    lines.append(
        f"1. 수급: {br.supply_100}점 (가중치 {_weight_pct(br.w_supply)}{guard}) -> {br.supply_100 * br.w_supply:.1f}점"
    )
    guard = f" = 기본 {_weight_pct(base['chart'])} + 섹터 방어 재배분" if br.guard_applied else ""
    lines.append(
        f"2. 차트: {br.chart_100}점 (가중치 {_weight_pct(br.w_chart)}{guard}) -> {br.chart_100 * br.w_chart:.1f}점"
    )
    parts = " · ".join(f"{label}{v}" for label, v, _ in br.aux_parts)
    lines.append(
        f"3. 환경·재료: {br.aux_100}점 (가중치 {_weight_pct(br.aux_weight)}) -> {br.aux_points:.1f}점 ({parts})"
    )
    extras = f" + 보정({br.extras_note or f'{br.extras:+d}'})" if br.extras or getattr(br, "extras_capped", 0) else ""
    lines.append(f"> 합산 {br.weighted:.1f}점{extras} -> 최종 {item.total}점")
    for reason in getattr(br, "reasons", None) or []:
        if any(tok in reason for tok in ("호재 상한", "극단 괴리", "Threshold Guard", "Panic")):
            lines.append(f"* {reason}")
    return lines


def _plan_section_lines(
    plan: dict,
    *,
    currency: str = "KRW",
    code: str = "",
    name: str = "",
    price: int | None = None,
    atr_pct: float | None = None,
    upper: int = 0,
) -> list[str]:
    if not plan:
        return ["[매매 전략]", "* 매매 계획 데이터 없음"]
    entry = plan.get("entry") or 0
    target = plan.get("target") or 0
    stop = plan.get("stop") or 0
    lines = [
        "[매매 전략]",
        f"1. 진입가: {_money(entry, currency=currency)}",
        f"2. 목표가: {_money(target, currency=currency)}"
        f" ({plan.get('target_pct', 0):+.1f}%, {plan.get('target_label', '')})",
        f"3. 손절가: {_money(stop, currency=currency)}"
        f" ({plan.get('stop_pct', 0):+.1f}%, {plan.get('stop_label', '')})",
        f"* 손익비 (R/R Ratio): {float(plan.get('rr') or 0):.1f}배",
    ]
    if plan.get("low_reward"):
        lines.append("* 참고: 목표 여력 부족(ATR 기준) — 총점 감점 반영됨")
    try:
        from trading.entry_guard import analyze_rr_levels, format_rr_detail
        from utils.settings import get_entry_guard

        px = int(price or entry or 0)
        if px > 0 and stop and target:
            report = analyze_rr_levels(
                px,
                entry or px,
                stop,
                target,
                atr_pct=atr_pct if atr_pct is not None else plan.get("atr_pct"),
                upper_limit=upper,
                cfg=get_entry_guard(),
                code=code,
                name=name,
            )
            if report.net_rr + 1e-9 >= report.min_rr and report.feasible:
                report.verdict = "pass"
            else:
                report.verdict = "block"
            lines.append(format_rr_detail(report))
    except Exception as exc:
        lines.append(f"* 손익비 상세 진단 생략: {exc}")
    return lines


def chart_total_line(chart) -> str:
    """'> 차트 점수: 거래량 2 + 이평·추세 1 + RSI·MACD 4 + 스토캐스틱 4 = 11/20 -> 55점 · 목표 여력 부족 -10 -> 45점'.
    StockScore.raw_total(= base_total + plan_adjust) 와 같은 계산."""
    scores = [(label, int(getattr(chart, key))) for key, label in CHART_ITEMS]
    got, full = sum(v for _, v in scores), 5 * len(scores)
    base = round(got * 100 / full)
    text = " + ".join(f"{label} {v}" for label, v in scores) + f" = {got}/{full} -> {base}점"
    if chart.plan_adjust:
        text += f" · 목표 여력 부족 {chart.plan_adjust:+d} -> {base + chart.plan_adjust}점"
    return f"> 차트 점수: {text}"


def _chart_lines(item, br) -> list[str]:
    """[차트 상세 분석] — 차트 점수를 이루는 4개 채점 항목(각 5점)별 근거 + 점수 산출, 마지막에 차트 점수 합산식."""
    chart = item.chart
    view = chart.chart_view or {}
    lines = [f"[차트 상세 분석: 차트 점수 {br.chart_100}점]"]
    for n, (key, label) in enumerate(CHART_ITEMS, 1):
        if n > 1:
            lines.append("")
        lines.append(f"{n}. {label} ({int(getattr(chart, key))}/5점)")
        lines += [f" - {x}" for x in view.get(key, [])] or [" - 상세 근거 없음"]
    lines += ["", chart_total_line(chart)]
    return lines


def _aux_lines(item, br) -> list[str]:
    """[환경·재료 종합] — 섹터·시황·유동성·재료(각 5%)를 한 점수로 묶고 항목별 근거.
    첫 줄(머리줄)·마지막 줄(합산식)은 보이고 나머지는 펼치기 대상."""
    chart = item.chart
    lines = [f"[환경·재료 종합: {br.aux_100}점 (섹터·시황·유동성·재료 · 가중치 {_weight_pct(br.aux_weight)})]"]
    fit = chart.sector_fit
    sector_w = _weight_pct(br.w_sector)
    if fit is None:
        lines.append(f"1. 섹터: 업종 미확인 -> {br.sector_100}점 (가중치 {sector_w})")
    else:
        sec = fit.sector
        lines.append(f"1. 섹터 ({sec.name}: 보정 {fit.adjust:+d} -> {br.sector_100}점 · 가중치 {sector_w})")
        lines.append(f" - 테마: {_sector_plain_label(fit)}")
        ret5 = f", 5일 {sec.ret5:+.1f}%" if sec.ret5 is not None else ""
        lines.append(f" - 업종 등락: 금일 {sec.change_pct:+.2f}%{ret5}")
        lines.append(f" - 섹터 수급: {sec.flow_text}")
        lines.append(f" - 거래대금: {sec.volume_text}")
    if br.guard_applied:
        lines.append(f" - 본점수 {br.core_100:.0f} < {CORE_GUARD} -> 섹터 가중치 1/2 방어 (남은 비중은 수급·차트로)")

    lines += ["", f"2. 시황 ({br.market_100}점 · 가중치 {_weight_pct(br.w_market)})"]
    if chart.regime_market:
        lines.append(
            f" - {chart.regime_market} {chart.regime_label} · Market Score {chart.market_adjust:+d} (−30~+30, 0 = 50점)"
        )
        lines += [f" - {x}" for x in getattr(chart, "regime_lines", [])]
        if chart.market_panic:
            lines.append(" - 소속 시장 Panic -> 종합 점수 50점 상한")
    else:
        lines.append(" - 소속 시장 미확인 -> 중립 50점")

    liq = chart.liquidity
    lines += ["", f"3. 유동성 ({br.liquidity_100}점 · 가중치 {_weight_pct(br.w_liquidity)})"]
    lines += [f" - {x}" for x in liq.detail_lines()] if liq else [" - 미산출 -> 중립 50점"]

    cat = getattr(item, "catalyst", None)
    lines += ["", f"4. 재료·일정 ({br.event_100}점 · 가중치 {_weight_pct(br.w_event)})"]
    lines += [f" - {x}" for x in cat.lines] if cat else [" - news 옵션 미적용 -> 일정·트래픽 미분석, 중립 50점"]

    terms = " + ".join(f"{label} {v}×{_weight_pct(w)}" for label, v, w in br.aux_parts)
    lines += ["", f"> 환경·재료 점수: ({terms}) ÷ {_weight_pct(br.aux_weight)} = {br.aux_100}점 -> 총점 기여 {br.aux_points:.1f}점"]
    return lines


def format_total_item_report(
    rank: int,
    item,
    *,
    currency: str = "KRW",
    signals: str = "",
    buy_tag: str = "",
    show_holding: bool = False,
) -> str:
    """종목 1건 전문 리포트 (HTML). show_holding=True 이고 실보유일 때만 보유 줄 추가."""
    chart = item.chart
    br = item.score_breakdown()
    name = chart.name or item.data.name
    code = chart.code
    verdict = _verdict_text(item.total, news_blocked=item.news_blocked)
    action = _action_plain(item.total, news_blocked=item.news_blocked)

    head = [
        f"[{rank}] {bold(esc(f'{name} ({code})'))}",
        f"* 종합 점수: {bold(f'{item.total}점')} (판정: {esc(verdict)} · 액션: {esc(action)})",
    ]
    if item.news_blocked:
        head.append("* 치명적 악재 → 종합 0점 차단 (추천·매수 제외)")
    elif item.news:
        from trading.ai_news_analyzer import news_line

        head.append(f"* 뉴스: {esc(news_line(item.news))}")

    # 일반 텍스트 섹션 — '본점수 58 < 65' 같은 부등호가 HTML 파싱을 깨지 않도록 이스케이프.
    # 수급 6개 영역·차트 4개 항목·환경·재료 4개 항목은 머리줄(+합산식)만 보이고 상세는 눌러서 펼치기.
    supply = _supply_section_lines(item.sd)
    chart_part = _chart_lines(item, br)  # [머리줄, 항목들…, "", 합산식]
    aux_part = _aux_lines(item, br)  # [머리줄, 항목들…, "", 합산식]
    plan = chart.plan or {}
    px = int(plan.get("entry") or getattr(item.data, "current_price", 0) or 0)
    atr = None
    try:
        atr = float(getattr(chart, "atr_pct", None) or plan.get("atr_pct") or 0) or None
    except (TypeError, ValueError):
        atr = None
    sections: list[tuple[list[str], list[str]]] = [  # (보이는 줄, 접는 줄)
        (_score_summary_lines(item, br), []),
        (
            _plan_section_lines(
                plan, currency=currency, code=code, name=name, price=px, atr_pct=atr
            ),
            [],
        ),
        (supply[:1], supply[1:]),
        ([chart_part[0], chart_part[-1]], chart_part[1:-2]),
        ([aux_part[0], aux_part[-1]], aux_part[1:-2]),
    ]
    body: list[str] = []
    for visible, folded in sections:
        body.append(SEP)
        body += [esc(x) for x in visible]
        if folded:
            body.append(fold(folded))

    # 실보유만 표시 (미보유 '신규 매수' 문구는 출력하지 않음)
    scale = chart.scale_in
    if show_holding and scale and scale.held:
        body.append(SEP)
        body.append("[실잔고]")
        pts = f"{scale.adjust:+d}" if scale.adjust else "보정 없음"
        body.append(f"1. 추매 판정: {pts} — {esc(scale.label)}")
        body.append(f"2. 보유: {esc(scale.holding_text)}")
        if scale.reason:
            body.append(f" - {esc(scale.reason)}")

    if signals:
        body.append(f"* 조건 신호: {esc(signals)}")
    if buy_tag:
        body.append(f"* {esc(buy_tag)}")

    return "\n".join(head + body)


def format_rank_line(rank: int, item, *, signals: str = "", buy: bool = False) -> str:
    """그 외 순위 한 줄 (이모지 없음)."""
    br = item.score_breakdown()
    tag = " [후보]" if buy else ""
    sig = f" · {signals}" if signals else ""
    return (
        f"{rank}. {esc(item.data.label)} 총점 {bold(f'{item.total}점')}{tag}"
        f" (수급{br.supply_100} · 차트{br.chart_100} · 본점{br.core_100:.0f}"
        f" · {_action_plain(item.total, news_blocked=item.news_blocked)}){esc(sig)}"
    )


def format_watch_scan_section(
    *,
    when: str,
    target_group: str,
    strategy: str,
    found: int,
    passed: int,
    scored: int,
    buy_candidates: int,
    min_score: int,
    include_all: bool = False,
) -> list[str]:
    """[1] 관심종목 스캐닝 결과 — watch 리포트 맨 위 (시황은 종목별 환경·재료 > 시황 항목에 표시)."""
    mode = "전체 분석 (조건 미통과 포함)" if include_all else "조건 통과 종목 채점"
    return [
        SEP,
        f"[1] 관심종목 스캐닝 결과 ({when} 기준)",
        SEP,
        f"* 타겟 그룹: {target_group} (총 {found}종목)",
        f"* 적용 전략: {strategy}",
        f"* 스캔 모드: {mode}",
        f"* 스캔 결과: 조건 통과 {passed}종목 -> 채점 완료 {scored}종목",
        f"> 최종 매수 후보 (총점 {min_score}점 이상): {buy_candidates}종목",
    ]


def _signed_won(value: float) -> str:
    return f"{round(value):+,}원"


def format_external_account_report(pf, diagnosis=None) -> str:
    """타사 계좌 정보 (watch real {계좌}) — pf: trading.external_account.ExternalPortfolio. 평문.
    diagnosis: portfolio_advisor.AdvisorResult (있으면 [AI 계좌 종합 점검 결과]).
    종합 점수·대응 액션·AI 매매 지시는 계좌 분석(watch real anal {계좌}, format_external_analysis_report)."""
    broker = f" · {pf.broker}" if pf.broker else ""
    up = sum(1 for p in pf.evaluated if p.pnl > 0)
    down = sum(1 for p in pf.evaluated if p.pnl < 0)
    lines = [
        *section_title(1, f"[{pf.account}] 실시간 계좌 종합 관리"),
        f"* 기준: {pf.run_at:%m/%d %H:%M} 키움 현재가{broker} · {len(pf.positions)}종목",
        f"* 총 매입금액: {_money(pf.total_cost)}",
        f"* 총 평가금액: {_money(pf.total_value)}",
        f"* 총 평가손익: {_signed_won(pf.total_pnl)} ({pf.total_return_pct:+.2f}%)",
        f"> 수익 {up}종목 · 손실 {down}종목 · 보합 {len(pf.evaluated) - up - down}종목",
    ]
    if pf.failed:
        lines.append(f"> 현재가 조회 실패 {len(pf.failed)}종목은 합계에서 제외")
    lines += [SEP, "[보유 종목 현황] (비중 높은 순)"]
    for idx, p in enumerate(pf.positions, 1):
        h = p.holding
        holding = f" - 보유 수량: {h.qty:,}주 / 매입가: {round(h.avg_price):,}원"
        if not p.ok:
            lines += [f"{idx}. {h.name or h.code} [현재가 조회 실패: {p.error or '시세 없음'}]", holding]
            continue
        day = f" (당일 {p.change_pct:+.2f}%)" if p.change_pct is not None else ""
        loss_tag = ""
        try:
            from trading.position_action import ActionRules

            rules = ActionRules.from_settings()
            if p.return_pct <= rules.hard_stop_pct:
                if p.return_pct > rules.missed_stop_pct:
                    loss_tag = " - 손절 골든타임"
                else:
                    loss_tag = " - 손절 놓침 구간 — watch real anal 로 탈출가·청산가 확인"
        except Exception:
            pass
        lines += [
            f"{idx}. {h.name or h.code} [비중: {pf.weight_pct(p):.2f}%]{loss_tag}",
            f"{holding} / 현재가: {p.price:,}원{day}",
            f" - 손익: {round(p.pnl):,}원 / 수익률: {p.return_pct:.4f}% / 평가 {round(p.value):,}원",
        ]
    try:
        from trading.watch_real_depth import format_depth_sections

        depth_lines = format_depth_sections(pf)
        if depth_lines:
            # 빈 문자열은 심층/교차 섹션 구분 → SEP
            block: list[str] = []
            for ln in depth_lines:
                if ln == "":
                    if block:
                        lines += [SEP, *block]
                        block = []
                else:
                    block.append(ln)
            if block:
                lines += [SEP, *block]
    except Exception:
        pass
    if diagnosis is not None:
        loss_lines = list(getattr(diagnosis, "loss_min_lines", None) or [])
        if loss_lines:
            lines += [SEP, *loss_lines]
        lines += [SEP, "[AI 계좌 종합 점검 결과]"]
        if diagnosis.bullets:
            lines += [f"- {b}" for b in diagnosis.bullets]
            model = f" ({diagnosis.model})" if diagnosis.model else ""
            lines.append(f"> AI 참고 의견{model} · 주문·자동매매와 무관")
        else:
            lines.append(f"* SKIP — {diagnosis.skipped or '응답 없음'}")
    lines += [SEP, f"> 계좌 분석 (종합 점수 · 수익률 우선 대응 액션 · AI 매매 지시): watch real anal {pf.account}"]
    return "\n".join(lines)


def format_external_analysis_report(analysis) -> str:
    """타사 계좌 분석 (watch real anal {계좌}) — analysis: trading.position_action.AccountAnalysis. 평문."""
    from trading.position_action import ACTION_ORDER, format_overlay_checkup

    pf, rules = analysis.portfolio, analysis.rules
    labels = rules.labels()
    counts = " · ".join(f"{labels[k]} {analysis.count(k)}" for k in ACTION_ORDER)
    lines = [
        *section_title(1, f"[{pf.account}] 계좌 분석 · 포지션 대응 (수익률 우선)"),
        f"* 기준: {pf.run_at:%m/%d %H:%M} 키움 현재가 · {len(analysis.rows)}종목 (종합 점수 산출 {analysis.scored})",
        f"* 총 평가손익: {_signed_won(pf.total_pnl)} ({pf.total_return_pct:+.2f}%) · 평가 {_money(pf.total_value)}",
        f"* 대응 요약: {counts}",
        f"* 판단 규칙: {rules.text()}",
    ]
    try:
        lines += ["", *format_overlay_checkup(analysis)]
    except Exception:
        pass
    if pf.failed:
        lines.append(f"> 현재가 조회 실패 {len(pf.failed)}종목은 분석 제외")
    lines += [SEP, "[종목별 대응] (비중 높은 순)"]
    for idx, r in enumerate(analysis.rows, 1):
        p = r.position
        block = [
            f"{idx}. {p.holding.name or p.holding.code} {r.action.tag}",
            f" - 수익률: {p.return_pct:+.2f}% (비중: {r.weight_pct:.2f}%) / 손익: {round(p.pnl):,}원",
            f" - 종합스코어: {r.score_text()}",
        ]
        g = r.missed_guide
        if g is not None and g.stage != "손절 골든타임":
            for line in g.guide_lines:
                block.append(f" - {line}")
            block.append(f" - 대응 지침: {g.position_note}")
        note = (getattr(analysis, "tension_notes", None) or {}).get(p.holding.code)
        if note:
            block.append(f" - AI 긴장: {note}")
        block.append(f" > {r.action.reason}")
        lines += block
    if getattr(analysis, "tension_summary", ""):
        lines += [SEP, f"* AI 점수↔액션 긴장: {analysis.tension_summary}"]
    ladder = getattr(analysis, "winner_ladder_lines", None) or []
    if ladder:
        lines += [SEP, "[AI 익절 사다리] (수동 HTS · 주문 없음)"]
        lines += [f"- {ln}" for ln in ladder]
    try:
        from trading.watch_real_depth import build_cross_account_risk

        cross = build_cross_account_risk()
        if cross.lines and len(cross.lines) > 1:
            lines += [SEP, *cross.lines]
    except Exception:
        pass
    loss_lines = list(getattr(analysis, "loss_min_lines", None) or [])
    if not loss_lines and analysis.diagnosis is not None:
        loss_lines = list(getattr(analysis.diagnosis, "loss_min_lines", None) or [])
    if loss_lines:
        lines += [SEP, *loss_lines]
    diagnosis = analysis.diagnosis
    if diagnosis is not None:
        lines += [SEP, "[AI 매매 실행 지시]"]
        if diagnosis.bullets:
            lines += [f"- {b}" for b in diagnosis.bullets]
            model = f" ({diagnosis.model})" if diagnosis.model else ""
            lines.append(f"> AI 참고 의견{model} · 주문은 직접 실행 (자동매매와 무관)")
        else:
            lines.append(f"* SKIP — {diagnosis.skipped or '응답 없음'}")
    return "\n".join(lines)
