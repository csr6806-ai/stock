"""
멀티 타임프레임 수급 (1·5·20·60 거래일 외국인+기관 누적 순매수) — 매도 진단 수급 평가 모듈.

recm_sell_scoring 의 듀얼 트랙 합산 구조는 그대로 두고 evaluate_supply() 하나만 바꿔 끼우는(drop-in) 구조다.
금액 단위는 백만원, 비율은 '20일 평균 거래대금 대비 %' (종목 규모와 무관하게 비교).

  당일 수급(기본)    : 1일 합산 순매도가 평균 거래대금의 5% 미만 / 5~10% / 10% 이상 → 위험 +20 / +35 / +50
                       (금일 확정 전이면 ka10064 장중 추정치)
  A 주포 엑시트      : 20일 ≥ +20% 또는 60일 ≥ +30% 대규모 순매수였는데 5일 ≤ −10% · 1일 ≤ −5% 대규모 순매도
                       → +25 (수익 중이면 익절 트랙, 손실 중이면 위험 트랙)
  B 추세적 하락      : 1·5·20·60일 모두 순매도 + 주가 5일 하락 → 위험 +20, 손실 가속 점수 ×1.5
  C 건전한 눌림목    : 1일 순매도지만 20일·60일 순매수 유지, 1일 매도 < 20일 누적 매수의 10%
                       → 당일 수급 위험 점수 0점 (일시적 차익 실현)
판정 우선순위: A → B → C (A 는 5일 매도 전환까지 확인된 경우라 C 보다 먼저 본다)
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from api.ka10064 import fn_ka10064
from trading.sell_signal import SellSignal, day_label, eok, eok0, missing

WINDOWS = (1, 5, 20, 60)
SUPPLY_ROWS = 61  # 60 거래일 + 금일 잠정치 1행
AVG_VALUE_DAYS = 20
DAY_TIERS = ((10.0, 50, "치명적"), (5.0, 35, "경고"), (0.0, 20, "주의"))  # (평균 거래대금 대비 %, 점수, 강도)
LARGE_1D_PCT = 5.0
LARGE_5D_PCT = 10.0
LARGE_20D_PCT = 20.0
LARGE_60D_PCT = 30.0
PULLBACK_RATIO = 0.10
PTS_EXIT = 25
PTS_DOWNTREND = 20
DOWNTREND_LOSS_MULT = 1.5


# ---------------------------------------------------------------------------
# 장중 추정치 (ka10064)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IntradayEstimate:
    """ka10064 장중 외국인·기관 순매수 추정 (당일 누적, 백만원)."""

    tm: str  # HHmmss
    foreign: int
    institution: int
    prev_tm: str = ""
    prev_total: int | None = None

    @property
    def total(self) -> int:
        return self.foreign + self.institution

    @property
    def time(self) -> str:
        return f"{self.tm[:2]}:{self.tm[2:4]}"


def _signed(raw) -> int:
    text = str(raw or "0").replace(",", "").strip().replace("--", "-").replace("+", "")
    try:
        return int(float(text))
    except ValueError:
        return 0


def load_intraday_estimate(host: str, stock_code: str) -> IntradayEstimate | None:
    """가장 최근 추정 시점 1건 (집계 전이면 None)."""
    body = fn_ka10064(host, stock_code)
    if body.get("return_code") not in (0, "0", None):
        raise RuntimeError(body.get("return_msg") or "ka10064 조회 실패")
    rows = pd.DataFrame(body.get("opmr_invsr_trde_chart") or [], columns=["tm", "frgnr_invsr", "orgn"])
    if rows.empty:
        return None
    rows["f"] = rows["frgnr_invsr"].map(_signed)
    rows["o"] = rows["orgn"].map(_signed)
    rows = rows[(rows["f"] != 0) | (rows["o"] != 0)].sort_values("tm")
    if rows.empty:
        return None
    last = rows.iloc[-1]
    prev = rows.iloc[-2] if len(rows) > 1 else None
    return IntradayEstimate(
        str(last["tm"]), int(last["f"]), int(last["o"]),
        str(prev["tm"]) if prev is not None else "", int(prev["f"] + prev["o"]) if prev is not None else None,
    )


# ---------------------------------------------------------------------------
# 1·5·20·60일 누적
# ---------------------------------------------------------------------------


@dataclass
class SupplyWindows:
    foreign: dict[int, int]  # 기간 → 누적 순매수 (백만원)
    institution: dict[int, int]
    days: dict[int, int]  # 기간 → 실제 반영 거래일 수 (데이터가 짧으면 적음)
    avg_value: float  # 20일 평균 거래대금 (백만원, 금일 잠정 제외)
    basis: str  # 1일 값 기준: '금일 확정' / '금일 14:13 추정' / '10/06 확정'

    def net(self, n: int) -> int:
        return self.foreign[n] + self.institution[n]

    def pct(self, n: int) -> float:
        """누적 순매수 ÷ 20일 평균 거래대금 × 100 (부호 유지)."""
        return self.net(n) / self.avg_value * 100 if self.avg_value > 0 else 0.0

    @property
    def line(self) -> str:
        """'🗓️ (1일) -15,355억 / (5일) -4,200억 / (20일) -1,100억 / (60일) +5,000억'."""
        cells = [f"({n}일{'*' if self.days[n] < n else ''}) {eok0(self.net(n))}" for n in WINDOWS]
        return " / ".join(cells)

    @property
    def detail(self) -> str:
        cells = [
            f"{n}일 외인 {eok(self.foreign[n])}·기관 {eok(self.institution[n])}={eok(self.net(n))}({self.pct(n):+.1f}%)"
            for n in WINDOWS
        ]
        avg = f"20일 평균 거래대금 {self.avg_value / 100:,.0f}억" if self.avg_value > 0 else "평균 거래대금 없음"
        return f"1일 기준 {self.basis} · " + " · ".join(cells) + f" · {avg}"


def compute_windows(supply: pd.DataFrame | None, est: IntradayEstimate | None = None) -> SupplyWindows | None:
    """ka10059 일별 프레임(과거→최신) → 1·5·20·60일 누적. 누적합 한 번 + 인덱스 조회로 계산 (반복문 없음)."""
    if supply is None or supply.empty:
        return None
    df = supply.iloc[::-1].reset_index(drop=True)  # 최신→과거
    flows = df[["foreign", "institution"]].astype("int64")
    latest = df.iloc[0]
    day = day_label(latest["date"])
    if bool(latest["provisional"]):
        if est is not None:
            flows.iloc[0] = [est.foreign, est.institution]
            basis = f"{day} {est.time} 추정"
        else:
            basis = f"{day} 추정"
    else:
        basis = f"{day} 확정"
    sizes = np.minimum(np.array(WINDOWS), len(flows))
    picked = flows.cumsum().iloc[sizes - 1]
    confirmed = df.loc[~df["provisional"].astype(bool), "trade_value"]
    return SupplyWindows(
        foreign=dict(zip(WINDOWS, picked["foreign"].astype(int).tolist())),
        institution=dict(zip(WINDOWS, picked["institution"].astype(int).tolist())),
        days=dict(zip(WINDOWS, sizes.tolist())),
        avg_value=float(confirmed.head(AVG_VALUE_DAYS).mean() or 0) if not confirmed.empty else 0.0,
        basis=basis,
    )


def classify(w: SupplyWindows, falling: bool) -> str:
    """'exit'(A 주포 엑시트) / 'downtrend'(B 추세적 하락) / 'pullback'(C 건전한 눌림목) / ''."""
    p1, p5, p20, p60 = (w.pct(n) for n in WINDOWS)
    n1, n5, n20, n60 = (w.net(n) for n in WINDOWS)
    if (p20 >= LARGE_20D_PCT or p60 >= LARGE_60D_PCT) and p5 <= -LARGE_5D_PCT and p1 <= -LARGE_1D_PCT:
        return "exit"
    if max(n1, n5, n20, n60) < 0 and falling:
        return "downtrend"
    if n1 < 0 < n20 and n60 > 0 and -n1 < PULLBACK_RATIO * n20:
        return "pullback"
    return ""


# ---------------------------------------------------------------------------
# 신호
# ---------------------------------------------------------------------------


@dataclass
class SupplyAssessment:
    risk: list[SellSignal] = field(default_factory=list)
    profit: list[SellSignal] = field(default_factory=list)
    loss_multiplier: float = 1.0  # 손실 가속 점수 배수 (B 패턴 1.5)
    windows: SupplyWindows | None = None
    pattern: str = ""


def _kind(frgn: int, orgn: int) -> str:
    if frgn < 0 and orgn < 0:
        return "양매도"
    if frgn < 0 < orgn:
        return "외인 매도 우위"
    return "기관 매도 우위" if orgn < 0 else "순매수"


def _day_signal(w: SupplyWindows) -> SellSignal:
    n1, share = w.net(1), abs(w.pct(1))
    pts, level = 0, ""
    if n1 < 0:
        pts, level = next(((p, lv) for floor, p, lv in DAY_TIERS if share >= floor), DAY_TIERS[-1][1:])
        if w.avg_value <= 0:
            pts, level = DAY_TIERS[-1][1:]
    tiers = " / ".join(f"{f:g}%↑ +{p}" for f, p, _ in DAY_TIERS)
    verdict = f"순매도 {share:.1f}% ({level}) → +{pts}" if pts else "합산 순매수 → 해당 없음"
    text = ""
    if pts:
        text = f"{w.basis} {_kind(w.foreign[1], w.institution[1])} {eok0(n1)}"
        text += f" (평균 거래 {share:.1f}% 이탈)" if w.avg_value > 0 else ""
    check = f"{w.detail} ({tiers}) → {verdict}"
    return SellSignal("supply_day", "risk", "", "수급-당일", pts, DAY_TIERS[0][1], text, check)


def evaluate_supply(
    supply: pd.DataFrame | None,
    est: IntradayEstimate | None = None,
    *,
    return_pct: float | None = None,
    falling: bool = False,
    supply_err: str = "",
    est_err: str = "",
) -> SupplyAssessment:
    """수급 평가 (drop-in): 당일 기본 점수 + A/B/C 패턴 보정. 위험·익절 트랙에 넣을 신호와 손실 가속 배수를 돌려준다."""
    w = compute_windows(supply, est)
    if w is None:
        why = supply_err or est_err or "ka10059"
        return SupplyAssessment(risk=[missing("supply_day", "risk", "", "수급-당일", DAY_TIERS[0][1], why)])

    out = SupplyAssessment(windows=w, pattern=classify(w, falling))
    day = _day_signal(w)
    rule = (
        f"A 엑시트: 20일≥+{LARGE_20D_PCT:g}% 또는 60일≥+{LARGE_60D_PCT:g}% & 5일≤-{LARGE_5D_PCT:g}% & 1일≤-{LARGE_1D_PCT:g}% → +{PTS_EXIT}"
        f" · B 추세하락: 전 기간 순매도 & 5일 주가 하락 → +{PTS_DOWNTREND}, 손실 가속 ×{DOWNTREND_LOSS_MULT:g}"
        f" · C 눌림목: 1일 매도 & 20·60일 매수 & 1일 매도 < 20일 매수×{PULLBACK_RATIO:.0%} → 당일 위험 0"
    )
    pattern_check = f"{w.line} · 5일 주가 {'하락' if falling else '하락 아님'} · {rule}"

    if out.pattern == "exit":
        in_profit = return_pct is not None and return_pct >= 0
        out_sig = SellSignal(
            "supply_exit", "profit" if in_profit else "risk", "", "수급-추세이탈", PTS_EXIT, PTS_EXIT,
            f"20·60일 누적 매수 후 5일·1일 대규모 매도 전환 — 고점 물량 넘기기 ({'익절' if in_profit else '위험'} 트랙)",
            f"{pattern_check} → A 주포 엑시트 +{PTS_EXIT}", sub=w.line,
        )
        (out.profit if in_profit else out.risk).append(out_sig)
    elif out.pattern == "downtrend":
        out.loss_multiplier = DOWNTREND_LOSS_MULT
        out.risk.append(SellSignal(
            "supply_trend", "risk", "", "수급-추세하락", PTS_DOWNTREND, PTS_DOWNTREND,
            f"1·5·20·60일 모두 순매도 + 5일 주가 하락 (수급 주체 부재), 손실 가속 ×{DOWNTREND_LOSS_MULT:g}",
            f"{pattern_check} → B 추세적 하락 +{PTS_DOWNTREND}", sub=w.line,
        ))
    elif out.pattern == "pullback":
        voided = day.points
        ratio = -w.net(1) / w.net(20)
        day.check += f" → C 눌림목 방어로 +{voided} 무효화"
        day.points, day.text = 0, ""
        out.risk.append(SellSignal(
            "supply_guard", "risk", "", "수급-방어", 0, None,
            f"{w.basis} {_kind(w.foreign[1], w.institution[1])}({eok0(w.net(1))}) 발생했으나 20일 누적({eok0(w.net(20))}) "
            f"대비 {ratio:.0%}로 미미 → 눌림목 판정 (당일 수급 위험 +{voided} → 0)",
            f"{pattern_check} → C 건전한 눌림목", sub=w.line, note=True,
        ))
    else:
        day.check += f" · {pattern_check} → 패턴 없음"
    if day.points and not out.risk and not out.profit:
        day.sub = w.line
    out.risk.insert(0, day)
    return out
