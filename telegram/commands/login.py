from utils import session
import time
import requests
from api.au10001 import fn_au10001
from utils.public_ip import append_public_ip_to_message
from config.config import paper_app_key, paper_app_secret, paper_host_url, real_app_key, real_app_secret, real_host_url

_MODE_CONFIG = {
    "paper": {
        "host": paper_host_url,
        "app_key": paper_app_key,
        "app_secret": paper_app_secret,
        "label": "모의투자",
    },
    "real": {
        "host": real_host_url,
        "app_key": real_app_key,
        "app_secret": real_app_secret,
        "label": "실제투자",
    },
}


def _login_fail(message: str) -> str:
    return append_public_ip_to_message(message)


def handle_login(mode: str) -> str:
    config = _MODE_CONFIG.get(mode)
    if config is None:
        return "잘못된 로그인 모드입니다."

    label = config["label"]
    app_key = config["app_key"]
    app_secret = config["app_secret"]

    if not app_key or not app_secret:
        return f"{label} 앱 키 또는 시크릿이 config/config.py에 설정되지 않았습니다."

    print(f"[DEBUG] 로그인 모드: {mode}, 호출 호스트 URL: {config['host']}")
    print(f"[DEBUG] 로그인 시도 - AppKey: {app_key}, AppSecret: {app_secret}")

    result = None
    for attempt in range(3):
        try:
            result = fn_au10001(config["host"], app_key, app_secret)
        except requests.RequestException as exc:
            if attempt == 2:
                return _login_fail(f"{label} 토큰 발급 요청 실패: {exc}")
            time.sleep(1)  # 재시도 대기
            continue
        else:
            break

    if result is None:
        return _login_fail(f"{label} 토큰 발급 요청 실패: 결과가 없습니다.")

    return_code = result.get("return_code")
    if return_code != 0:
        error_msg = result.get("return_msg") or "알 수 없는 오류"
        return _login_fail(f"{label} 토큰 발급 실패: {error_msg}")

    token = result.get("token")
    expires_dt = result.get("expires_dt")

    if not token:
        error_msg = result.get("return_msg") or "알 수 없는 오류"
        return _login_fail(f"{label} 토큰 발급 실패: {error_msg}")

    session.set_session(token=token, mode=mode, host_url=config["host"])

    from api.ka00001 import fn_ka00001_all

    try:
        for page in fn_ka00001_all(config["host"]):
            acct = page.get("acctNo") or page.get("acct_no") or page.get("acnt_no")
            if acct:
                session.set_token_account_number(str(acct))
                break
    except Exception as exc:
        print(f"[login] 계좌번호(ka00001) 조회 실패: {exc}", flush=True)

    from trading.holdings_watch import reset_holdings_snapshot

    reset_holdings_snapshot(f"login {mode}")

    session.debug_print_session()
    print(f"[DEBUG] 로그인 모드: {mode}, 토큰: {token[:8]}...")

    from utils.account import (
        account_number_base,
        config_vs_token_account_message,
        get_account_number,
        get_api_account_number,
        get_trading_mode_label,
    )

    try:
        acnt_no = get_account_number(mode=mode)
        api_acnt = get_api_account_number(mode=mode)
    except RuntimeError as exc:
        return str(exc)

    login_msg = (
        f"{label} 로그인 성공\n"
        f"구분: {get_trading_mode_label(mode)}\n"
        f"HTS 계좌(8자리): {account_number_base(acnt_no)}\n"
        f"API 조회 계좌: {api_acnt}"
    )
    mismatch = config_vs_token_account_message(mode=mode)
    if mismatch:
        login_msg += f"\n\n{mismatch}"
    from telegram.commands.report import fetch_account_report_text

    report = fetch_account_report_text()
    if report:
        return f"{login_msg}\n\n{report}"
    return (
        f"{login_msg}\n\n"
        "(로그인 직후 잔고 조회에 실패했습니다. 잠시 후 r 명령으로 확인해 주세요.)"
    )


