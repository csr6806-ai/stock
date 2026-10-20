"""프로그램 실행 중 키움 API 세션 상태를 보관한다."""

_tokens: dict[str, str] = {}
_trading_mode: str | None = None  # "paper" | "real"
_host_url: str | None = None
_api_acct_no: str | None = None  # ka00001 — 토큰에 연결된 10자리 계좌


def set_session(*, token: str, mode: str, host_url: str) -> None:
    global _tokens, _trading_mode, _host_url, _api_acct_no
    print(f"[DEBUG] set_session 호출 - mode={mode}, token={token[:8]}... host_url={host_url}")
    _tokens[mode] = token
    _trading_mode = mode
    _host_url = host_url
    _api_acct_no = None


def set_token_account_number(acct_no: str) -> None:
    global _api_acct_no
    _api_acct_no = acct_no.replace("-", "").strip() or None
    if _api_acct_no:
        print(f"[DEBUG] API 토큰 계좌(ka00001): {_api_acct_no}", flush=True)


def get_token_account_number() -> str | None:
    return _api_acct_no


def get_token(mode: str | None = None) -> str | None:
    global _tokens
    if mode:
        return _tokens.get(mode)
    return _tokens.get(_trading_mode) if _trading_mode else None


def get_trading_mode() -> str | None:
    return _trading_mode


def get_host_url() -> str | None:
    return _host_url


def get_socket_url() -> str | None:
    """현재 로그인 호스트에 맞는 WebSocket 베이스 URL."""
    from config.config import paper_host_url, paper_socket_url, real_host_url, real_socket_url

    host = _host_url
    if host == paper_host_url:
        return paper_socket_url
    if host == real_host_url:
        return real_socket_url
    return None


def is_logged_in() -> bool:
    return bool(_tokens)


def debug_print_session() -> None:
    print("[DEBUG] 세션 상태:")
    print(f"모드별 토큰: {_tokens}")
    print(f"현재 모드: {_trading_mode}")
    print(f"호스트 URL: {_host_url}")


def clear_session() -> None:
    """세션 정보 초기화"""
    global _tokens, _trading_mode, _host_url, _api_acct_no
    from realtime.dostk_ws_engine import shutdown_engine

    shutdown_engine()
    _tokens = {}
    _trading_mode = None
    _host_url = None
    _api_acct_no = None
    print("[DEBUG] 세션 정보가 초기화되었습니다.")


