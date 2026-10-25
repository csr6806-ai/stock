"""로그인 모드(모의/실전)에 맞는 계좌번호."""

from __future__ import annotations

from config import config as _cfg
from utils import session

_MODE_LABEL = {"paper": "모의투자", "real": "실전투자"}


def get_trading_mode_label(mode: str | None = None) -> str:
    m = mode or session.get_trading_mode() or "paper"
    return _MODE_LABEL.get(m, m)


def _digits_only(raw: str) -> str:
    return raw.replace("-", "").strip()


def account_number_base(digits: str) -> str:
    """HTS에 보이는 8자리 계좌(10자리면 앞 8자리)."""
    d = _digits_only(digits)
    if len(d) >= 8:
        return d[:8]
    return d


def get_account_number(*, mode: str | None = None) -> str:
    """config에 적은 계좌번호(8~10자리)."""
    m = mode or session.get_trading_mode() or "paper"
    if m == "real":
        raw = (
            getattr(_cfg, "real_account_number", "")
            or getattr(_cfg, "account_number_real", "")
            or ""
        ).strip()
        if not raw:
            raise RuntimeError(
                "실전 로그인 중입니다. config/config.py에 "
                "real_account_number(실전 계좌번호)를 설정해 주세요."
            )
        return _digits_only(raw)

    raw = (
        getattr(_cfg, "paper_account_number", "")
        or getattr(_cfg, "account_number", "")
        or ""
    ).strip()
    if not raw:
        raise RuntimeError(
            "config/config.py에 paper_account_number(모의 계좌번호)를 "
            "설정해 주세요."
        )
    return _digits_only(raw)


def get_api_account_number(*, mode: str | None = None) -> str:
    """REST TR용 계좌번호 — HTS 8자리. (로그인 후 ka00001 기준, TR은 8자리로 동작 확인됨)"""
    token_acct = session.get_token_account_number()
    if token_acct:
        return account_number_base(_digits_only(token_acct))

    m = mode or session.get_trading_mode() or "paper"
    digits = _digits_only(get_account_number(mode=m))
    if len(digits) >= 8:
        return account_number_base(digits)
    return digits


def config_vs_token_account_message(*, mode: str | None = None) -> str | None:
    """config 계좌와 토큰(ka00001) 계좌 8자리가 다를 때 안내 문구."""
    token_acct = session.get_token_account_number()
    if not token_acct:
        return None
    m = mode or session.get_trading_mode() or "paper"
    try:
        configured = get_account_number(mode=m)
    except RuntimeError:
        return None
    if account_number_base(configured) == account_number_base(token_acct):
        return None
    return (
        f"[주의] config 계좌({account_number_base(configured)})와 "
        f"API 토큰 계좌(키움 {token_acct}, HTS {account_number_base(token_acct)})가 "
        "다릅니다. HTS 예수금과 다르게 나올 수 있습니다.\n"
        "키움 Open API·앱키가 HTS에서 보는 그 계좌에 연결돼 있는지 확인하거나, "
        "config의 real_account_number를 토큰 계좌 8자리와 맞춰 주세요."
    )


def api_host_label() -> str:
    host = session.get_host_url() or ""
    if "mockapi" in host:
        return "모의투자 API"
    if "api.kiwoom.com" in host:
        return "실전 API"
    return host or "미로그인"
