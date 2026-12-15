"""숫자·수량·종목코드 파싱 공통 유틸.

키움 REST 응답은 숫자를 '+61,300' · '-000000012345' · '--19'(하락 부호 중복) 같은 문자열로 준다.
  to_float          : 부호 포함 숫자 → float (빈 값·NaN·해석 불가 → default, absolute=True 면 절대값)
  abs_int           : 부호를 버린 정수 (호가 · 잔고 수량 · 단가)
  parse_qty         : 사용자 입력·잔고 수량 '1,234' → int (소수·문자 → default)
  normalize_stk_cd  : A005930 · 5930 · KRX 접두 코드 → 6자리 종목코드
"""

from __future__ import annotations

import math


def to_float(raw, default: float | None = 0.0, *, absolute: bool = False) -> float | None:
    """'1,234' · '+61300' · '--19' · 12.5 → float. None · 빈 값 · NaN · NA · 무한대 · 해석 불가면 default."""
    if raw is None:
        return default
    # pandas.NA / NaT / NAType — float(pd.NA) 는 TypeError 를 내므로 선행 차단
    try:
        import pandas as pd

        if not isinstance(raw, (str, bytes, dict, list, tuple)) and pd.isna(raw):
            return default
    except (TypeError, ValueError):
        return default
    except Exception:
        pass
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return default
    else:
        text = str(raw).replace(",", "").strip()
        if text in ("", "<NA>", "NaT", "nan", "NaN", "None"):
            return default
        digits = text.lstrip("+-")
        if not digits:
            return default
        try:
            value = float(digits)
        except ValueError:
            return default
        if text.startswith("-"):
            value = -value
    if not math.isfinite(value):
        return default
    return abs(value) if absolute else value


def abs_int(raw) -> int:
    """'-61,300' · '+1234.0' → 부호 없는 정수. 해석 불가면 0."""
    return int(to_float(raw, 0.0, absolute=True))


def parse_qty(raw, default: int | None = 0) -> int | None:
    """'1,234' → 1234. 소수·문자 등 정수로 읽을 수 없으면 default."""
    try:
        return int(str(raw).replace(",", "").strip())
    except ValueError:
        return default


def normalize_stk_cd(raw) -> str:
    """A005930 → 005930, 5930 → 005930, 7자리 이상이면 끝 6자리."""
    value = str(raw).strip()
    if len(value) >= 7 and value[0].isalpha():
        return value[1:7]
    if value.isdigit():
        return value.zfill(6)
    return value[-6:] if len(value) > 6 else value


def format_won_clear(raw) -> str:
    """원 금액을 쉼표 + 억/만원 병기로 명확히. 예: 100000536 → '100,000,536원 (1.00억)'."""
    try:
        n = int(abs_int(raw))
    except Exception:
        n = 0
    if abs(n) >= 100_000_000:
        return f"{n:,}원 ({n / 100_000_000:.2f}억)"
    if abs(n) >= 10_000:
        return f"{n:,}원 ({n / 10_000:,.0f}만원)"
    return f"{n:,}원"
