import sys
from telegram.commands.login import handle_login
from telegram.commands.mkhr import handle_mkhr
from telegram.commands.rank import handle_rank_menu, handle_rank
from telegram.commands.rsv import (
    handle_rsv_add,
    handle_rsv_add_once,
    handle_rsv_list,
    handle_rsv_remove,
    handle_rsv_remove_all,
)
from telegram.commands.slr import handle_slr
from telegram.commands.stls import handle_start_stls, handle_stop_stls
from telegram.commands.stts import handle_stts
from telegram.commands.tpr import handle_tpr
from telegram.login_renewal import set_renewal_time
from api.ka10001 import fn_ka10001
from telegram.tel_send import send_message


def dispatch_command(text: str) -> str | None:
    """명령어를 파싱하고 처리 결과 메시지를 반환한다. 알 수 없는 명령은 None."""
    command = text.strip()
    lower_command = command.lower()

    if lower_command == "power off":
        print("프로그램 종료 명령 수신")
        sys.exit(0)

    if lower_command == "login paper":
        return handle_login("paper")
    if lower_command == "login real":
        return handle_login("real")

    if lower_command.startswith("mkhr "):
        parts = command.split()
        if len(parts) != 3:
            return "사용법: mkhr {시작시간} {종료시간} (예: mkhr 9:30 15:00)"
        return handle_mkhr(parts[1], parts[2])

    if lower_command.startswith("tpr "):
        value = command[4:].strip()
        if not value:
            return "사용법: tpr {익절 기준} (예: tpr 5)"
        return handle_tpr(value)

    if lower_command.startswith("slr "):
        value = command[4:].strip()
        if not value:
            return "사용법: slr {손절 기준} (예: slr 10)"
        return handle_slr(value)

    if lower_command == "stts":
        return handle_stts()

    if lower_command == "start stls":
        return handle_start_stls()

    if lower_command == "stop stls":
        return handle_stop_stls()

    # rank 명령어
    if lower_command == "rank":
        return handle_rank_menu()

    if lower_command.startswith("rank "):
        rank_type = command[5:].strip()
        if not rank_type.isdigit() or rank_type not in ["1", "2", "3", "4"]:
            return "사용법: rank {1~4} (예: rank 2)"
        return handle_rank(rank_type)

    if lower_command.startswith("rsv "):
        rest = command[4:].strip()
        lower_rest = rest.lower()

        if lower_rest == "list":
            return handle_rsv_list()

        if lower_rest.startswith("once "):
            once_rest = rest[5:].strip()
            parts = once_rest.split(None, 1)
            if len(parts) != 2:
                return "사용법: rsv once {시간} {명령어} (예: rsv once 10:00 buy 005930 5)"
            return handle_rsv_add_once(parts[0], parts[1])

        if lower_rest.startswith("remove "):
            remove_target = rest[len("remove "):].strip()
            if not remove_target:
                return "사용법: rsv remove {일련번호|all} (예: rsv remove 1)"
            if remove_target.lower() == "all":
                return handle_rsv_remove_all()
            return handle_rsv_remove(remove_target)

        parts = rest.split(None, 1)
        if len(parts) != 2:
            return "사용법: rsv {시간} {명령어} (예: rsv 10:00 buy 005930 5)"
        return handle_rsv_add(parts[0], parts[1])

    # login renewal HH:MM 명령
    if lower_command.startswith("login renewal "):
        time_part = command[len("login renewal "):].strip()
        success = set_renewal_time(time_part)
        if success:
            return f"토큰 갱신 시간이 {time_part}으로 설정되었습니다."
        else:
            return "시간 형식이 올바르지 않습니다. HH:MM 24시간 형식으로 입력하세요."

    # srch {종목코드|종목명}
    if lower_command.startswith("srch "):
        query = command[5:].strip()
        if not query:
            return "종목 코드 또는 종목명을 입력해 주세요. (예: srch 삼성전자)"
        from utils.stock_lookup import resolve_stk_cd

        stk_cd, resolve_err = resolve_stk_cd(query)
        if resolve_err or not stk_cd:
            return resolve_err or "종목을 찾지 못했습니다."
        try:
            from utils import session
            host_url = session.get_host_url()
            if not host_url:
                return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."
            result = fn_ka10001(host_url, stk_cd)
        except Exception as e:
            return f"종목 정보 조회 중 오류가 발생했습니다: {e}"
        if result.get("return_code") != 0:
            return f"종목 정보 조회 실패: {result.get('return_msg', '알 수 없는 오류')}"

        # 주요 종목 정보 편집
        info = []
        info.append(f"종목명: {result.get('stk_nm', '')} ({result.get('stk_cd', '')})")
        info.append(f"현재가: {result.get('cur_prc', '')} 원")
        info.append(f"등락율: {result.get('flu_rt', '')} %")
        info.append(f"시가총액: {result.get('mac', '')} 억원")
        info.append(f"PER: {result.get('per', '')}")
        info.append(f"EPS: {result.get('eps', '')}")
        info.append(f"ROE: {result.get('roe', '')}")
        info.append(f"거래량: {result.get('trde_qty', '')} 주")

        return "\n".join(info)

    # buy {종목코드} {수량} [지정가]
    if lower_command.startswith("buy "):
        parts = command.split()
        if len(parts) < 3:
            return "사용법: buy {종목코드} {수량} [지정가]"

        stk_cd = parts[1]
        try:
            ord_qty = int(parts[2])
        except ValueError:
            return "수량은 정수로 입력해 주세요."

        ord_uv = None
        if len(parts) >= 4:
            try:
                ord_uv = int(parts[3])
            except ValueError:
                return "지정가는 정수로 입력해 주세요."

        from utils import session
        host_url = session.get_host_url()
        if not host_url:
            return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."

        try:
            from api.kt10000 import fn_kt10000
            result = fn_kt10000(host_url, stk_cd, ord_qty, ord_uv)
        except Exception as e:
            return f"매수 주문 중 오류가 발생했습니다: {e}"

        if result.get("return_code") != 0:
            return f"매수 주문 실패: {result.get('return_msg', '알 수 없는 오류')}"

        order_no = result.get("ord_no") or "-"
        return f"매수 주문 접수 완료: 주문번호 {order_no}"

    if lower_command in ("report", "r"):
        from telegram.commands.report import handle_report

        return handle_report()

    # stts default 명령
    if lower_command == "stts default":
        from telegram.login_renewal import reset_renewal_settings
        from utils import session
        
        # 갱신 시간 기본값 복원
        reset_renewal_settings()
        
        # 세션 초기화
        session.clear_session()
        
        return "모든 설정이 기본값으로 되돌렸습니다. 다시 로그인해 주세요."

    # help 명령
    if lower_command == "help":
        help_text = [
            "[1] AI-Stock 사용 가능한 명령어 목록",
            "",
            "[로그인] 관련:",
            "  login paper - 모의투자 계정으로 로그인",
            "  login real - 실전투자 계정으로 로그인",
            "  login renewal HH:MM - 토큰 갱신 시간 설정 (예: login renewal 08:50)",
            "",
            "조회 관련:",
            "  srch {종목코드} - 종목 기본 정보 조회 (예: srch 005930)",
            "  report 또는 r - 계좌 평가 현황 및 보유 종목 조회",
            "",
            "주문 관련:",
            "  buy {종목코드} {수량} - 시장가 매수 (예: buy 005930 10)",
            "  buy {종목코드} {수량} {지정가} - 지정가 매수 (예: buy 005930 10 70000)",
            "  sell {종목코드} {수량} - 시장가 매도 (예: sell 005930 5)",
            "",
            "[설정] 관련:",
            "  mkhr {시작} {종료} - 장 시간 설정 (예: mkhr 9:30 15:00)",
            "  tpr {익절%} - 익절 기준 설정 (예: tpr 5 → +5% 도달 시 익절)",
            "  slr {손절%} - 손절 기준 설정 (예: slr 10 → -10% 도달 시 손절)",
            "  start stls - 스탑로스/익절 모니터링 시작",
            "  stop stls - 스탑로스/익절 모니터링 중지",
            "  stts - 현재 설정값 확인",
            "  stts default - 모든 설정을 기본값으로 복원",
            "",
            "프로그램:",
            "  power off - 프로그램 종료",
            "  help - 이 도움말 보기",
            "",
            "상위 종목 조회:",
            "  rank - 상위 종목 메뉴 표시",
            "  rank {1~4} - 상위 20개 조회 (1:거래대금, 2:상승률, 3:거래량, 4:인기검색)",
        ]
        return "\n".join(help_text)

    return None
