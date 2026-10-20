"""체결 CSV 경로 — logs/YYYYMMDD_paper.csv · logs/YYYYMMDD_real.csv"""

from __future__ import annotations

from pathlib import Path

_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

_TAG_PAPER = "paper"
_TAG_REAL = "real"


def mode_file_tag(mode: str | None = None) -> str:
    from utils import session

    m = mode or session.get_trading_mode() or "paper"
    return _TAG_REAL if m == "real" else _TAG_PAPER


def mode_label_from_tag(tag: str) -> str:
    return "실전투자" if tag == _TAG_REAL else "모의투자"


def log_csv_path(day: str, mode: str | None = None) -> Path:
    tag = mode_file_tag(mode)
    return _LOG_DIR / f"{day}_{tag}.csv"


def legacy_log_csv_path(day: str) -> Path:
    """구 형식 logs/YYYYMMDD.csv (읽기·log 호환용)."""
    return _LOG_DIR / f"{day}.csv"


def log_dir() -> Path:
    return _LOG_DIR


def existing_logs_for_day(day: str) -> list[Path]:
    """해당 일자의 체결 CSV (paper, real, legacy 순, 존재하는 것만)."""
    seen: set[Path] = set()
    ordered: list[Path] = []
    for p in (
        log_csv_path(day, "paper"),
        log_csv_path(day, "real"),
        legacy_log_csv_path(day),
    ):
        if p.is_file() and p not in seen:
            seen.add(p)
            ordered.append(p)
    return ordered
