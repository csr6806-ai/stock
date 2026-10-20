"""삼성증권 잔고 엑셀(BALANCE_*.xlsx, 시트 '잔고') 파서 — 타사 계좌 '삼증' 등록용.

  시트 구조 (헤더 없음, 위에서부터):
    계좌번호 | 비용반영
    7083932881-15 [연금저축 CMA] 최수린 | 반영
    평가손익 | 총매수금액 | 추정자산 | 수익률 | 총평가금액 | 실현손익
    -3096255 | 37001975 | ...
    구분 | 종목명 | 평가손익 | 수익률 | 잔고 | 가능 | 손익분기 | 현재가 | 매수평균 | 매수금액 | 평가금액 | ...   ← 컬럼 헤더 (보통 5번째 줄)
    (빈칸) | LG | 7373 | 1.46 | 5 | ...                                                                  ← 종목 데이터
  헤더 줄 위치는 고정값 대신 '종목명'·'잔고' 가 함께 있는 줄을 찾는다. 엑셀에는 종목코드가 없어 종목명으로 코드를 찾는다.
  매입평균단가는 반올림된 '매수평균' 대신 매수금액 ÷ 잔고 로 정확히 계산한다.
"""

from __future__ import annotations

import math
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from trading.external_account import Lot

_REQUIRED = ("종목명", "잔고", "매수금액")


@dataclass
class SamsungRow:
    name: str
    qty: int
    cost: float  # 매수금액
    avg_shown: float | None = None  # 매수평균 (표시값)
    price: float | None = None  # 엑셀 저장 시점 현재가
    value: float | None = None  # 평가금액

    def lot(self) -> Lot:
        return Lot(name=self.name, qty=self.qty, avg_price=self.cost / self.qty)


@dataclass
class SamsungSheet:
    path: Path
    account: str = ""  # '7083932881-15 [연금저축 CMA] 최수린'
    total_cost: float | None = None  # 상단 총매수금액
    total_value: float | None = None  # 상단 총평가금액
    rows: list[SamsungRow] = field(default_factory=list)

    @property
    def rows_cost(self) -> float:
        return sum(r.cost for r in self.rows)

    @property
    def cost_matches(self) -> bool | None:
        """종목별 매수금액 합계 = 상단 총매수금액 (1원 오차 허용). 상단 값이 없으면 None."""
        return None if self.total_cost is None else abs(self.rows_cost - self.total_cost) <= 1


def _num(value) -> float | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def _text(value) -> str:
    return "" if value is None or (isinstance(value, float) and math.isnan(value)) else str(value).strip()


def _below(raw: pd.DataFrame, label: str, before: int) -> object | None:
    """label 칸 바로 아래 칸 값 (헤더 줄 위쪽에서만 찾음)."""
    for r in range(min(before, len(raw) - 1)):
        for c, cell in enumerate(raw.iloc[r]):
            if _text(cell) == label:
                return raw.iat[r + 1, c]
    return None


def parse_samsung_balance(path: Path | str) -> SamsungSheet:
    """잔고 엑셀 1개 → SamsungSheet. 헤더 줄을 못 찾거나 필수 컬럼이 없으면 ValueError."""
    path = Path(path)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # openpyxl 'no default style' 경고
        raw = pd.read_excel(path, sheet_name=0, header=None, dtype=object)
    header_idx = next(
        (i for i in range(len(raw)) if {"종목명", "잔고"} <= {_text(c) for c in raw.iloc[i]}),
        None,
    )
    if header_idx is None:
        raise ValueError(f"{path.name}: '종목명'·'잔고' 컬럼 헤더 줄을 찾지 못했습니다")
    col: dict[str, int] = {}
    for idx, cell in enumerate(raw.iloc[header_idx]):
        col.setdefault(_text(cell), idx)
    missing = [k for k in _REQUIRED if k not in col]
    if missing:
        raise ValueError(f"{path.name}: 필수 컬럼 없음 {missing}")

    sheet = SamsungSheet(
        path,
        account=_text(_below(raw, "계좌번호", header_idx)),
        total_cost=_num(_below(raw, "총매수금액", header_idx)),
        total_value=_num(_below(raw, "총평가금액", header_idx)),
    )
    get = lambda r, key: raw.iat[r, col[key]] if key in col else None  # noqa: E731
    for r in range(header_idx + 1, len(raw)):
        name = _text(get(r, "종목명"))
        qty, cost = _num(get(r, "잔고")), _num(get(r, "매수금액"))
        if not name or not qty or qty <= 0 or not cost or cost <= 0:
            continue
        sheet.rows.append(
            SamsungRow(name, int(qty), cost, _num(get(r, "매수평균")), _num(get(r, "현재가")), _num(get(r, "평가금액")))
        )
    return sheet
