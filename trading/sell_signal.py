"""매도 진단 신호 공통 타입 — recm_sell_scoring(듀얼 트랙)과 supply_analyzer(수급 모듈)가 함께 쓴다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass
class SellSignal:
    key: str
    track: str  # profit / risk
    icon: str
    tag: str
    points: int
    max_points: int | None  # None = 가변(상한 없음)
    text: str  # 해당 시 사유 한 줄
    check: str  # 판정 근거 (미해당 포함)
    available: bool = True
    sub: str = ""  # 사유 아래 보조 줄 (예: 1/5/20/60일 수급 시계열)
    note: bool = False  # 0점이어도 요약에 보여 줄 판정 (예: 눌림목 방어로 위험 무효화)

    @property
    def hit(self) -> bool:
        return self.points > 0

    @property
    def shown(self) -> bool:
        return self.points > 0 or self.note


def missing(key: str, track: str, icon: str, tag: str, pts: int | None, why: str) -> SellSignal:
    return SellSignal(key, track, icon, tag, 0, pts, "", f"데이터 없음 ({why}) — 0점", available=False)


def day_label(dt: str) -> str:
    dt = str(dt)
    return "금일" if dt == datetime.now().strftime("%Y%m%d") else f"{dt[4:6]}/{dt[6:8]}"


def eok(million: float) -> str:
    return f"{million / 100:+,.1f}억"


def eok0(million: float) -> str:
    return f"{million / 100:+,.0f}억"
