import re
from telegram.commands.auto_cmd import handle_auto
from telegram.commands.buy import handle_buy
from telegram.commands.ccl import handle_ccl_command
from telegram.commands.blacklist_cmd import (
    handle_blacklist_add,
    handle_blacklist_list,
    handle_blacklist_remove,
)
from telegram.commands.cooldown_cmd import handle_cooldown
from telegram.commands.mxhold_cmd import handle_mxhold
from telegram.commands.sell import handle_sell
from telegram.commands.us_cmd import handle_us
from telegram.commands.watch_cmd import handle_watch
from telegram.commands.cond import handle_cond
from telegram.commands.ddcrs import handle_start_ddcrs, handle_stop_ddcrs
from telegram.commands.jggs import (
    handle_jggs_add,
    handle_jggs_clear,
    handle_jggs_list,
    handle_jggs_remove,
    handle_jggs_test,
    handle_start_jggs,
    handle_stop_jggs,
    handle_stop_jggs_test,
)
from telegram.commands.gdcrs import (
    handle_gdcrs_add,
    handle_gdcrs_clear,
    handle_gdcrs_intv,
    handle_gdcrs_list,
    handle_gdcrs_remove,
    handle_start_gdcrs,
    handle_stop_gdcrs,
)
from telegram.commands.analyze_cmd import handle_analyze, handle_analyze_holdings, handle_analyze_pool
from telegram.commands.anss_cmd import handle_anss
from telegram.commands.ip_cmd import handle_ip
from telegram.commands.log_cmd import handle_log
from telegram.commands.login import handle_login
from telegram.commands.mkhr import handle_mkhr
from telegram.commands.news_flag import pop_news_flag
from telegram.commands.pick_cmd import handle_pick
from telegram.commands.recm_cmd import (
    LEGACY_NOTICE as RECM_LEGACY_NOTICE,
    handle_recm_bt,
    handle_recm_help,
    handle_recm_perf,
    handle_recmchart,
    handle_recmsd,
    handle_recmtotal,
)
from telegram.commands.rank import (
    MAX_RANK_ITEMS,
    handle_rank,
    handle_rank_cmd,
    handle_rank_menu,
)
from telegram.commands.rsv import (
    handle_rsv_add,
    handle_rsv_add_once,
    handle_rsv_list,
    handle_rsv_remove,
    handle_rsv_remove_all,
    handle_rsv_time,
)
from telegram.commands.sched_cmd import handle_sched
from telegram.commands.slr import handle_slr
from telegram.commands.stls import handle_start_stls, handle_stop_stls
from telegram.commands.report import handle_report
from telegram.commands.stts import handle_stts
from telegram.commands.time_cmd import handle_time_command
from telegram.commands.tpr import handle_tpr
from telegram.commands.trst import handle_start_trst, handle_stop_trst, handle_trst
from telegram.login_renewal import set_renewal_time
from api.ka10001 import fn_ka10001
from telegram.tel_send import send_message


def dispatch_command(text: str) -> str | None:
    """명령어를 파싱하고 처리 결과 메시지를 반환한다. 알 수 없는 명령은 None.
    빈 문자열은 핸들러가 이미 직접 전송했다는 뜻 (호출 측은 추가 응답하지 않음)."""
    command = text.strip()
    lower_command = command.lower()

    if lower_command == "power off":
        from telegram.app_shutdown import power_off

        power_off()
    if lower_command.lstrip("/") == "restart":
        from telegram.app_shutdown import restart_program

        return restart_program()
    halt_command = lower_command.lstrip("/")
    if halt_command == "halt" or halt_command.startswith("halt "):
        from telegram.commands.halt_cmd import handle_halt

        parts = command.split()
        return handle_halt(parts[1:])
    if halt_command == "unhalt":
        from telegram.commands.halt_cmd import handle_unhalt

        return handle_unhalt()
    if lower_command in ("autoreload", "devreload") or lower_command.startswith(
        ("autoreload ", "devreload "),
    ):
        from telegram.commands.autoreload_cmd import handle_autoreload

        parts = command.split()
        head = parts[0].lower().lstrip("/")
        return handle_autoreload(parts[1:] if head in ("autoreload", "devreload") else parts)

    if lower_command == "login paper":
        return handle_login("paper")
    if lower_command == "login real":
        return handle_login("real")

    auto_command = lower_command.lstrip("/")
    if auto_command == "kis" or auto_command.startswith("kis "):
        from telegram.commands.kis_cmd import handle_kis

        return handle_kis(command)
    if auto_command.startswith("한투"):
        from telegram.commands.kis_cmd import handle_kis

        rest = command.strip()[2:].strip()
        return handle_kis("kis " + rest if rest else "kis")
    if (
        auto_command == "auto"
        or auto_command.startswith("auto ")
        or auto_command == "autobuy"
        or auto_command.startswith("autobuy ")
    ):
        return handle_auto(command)
    if auto_command == "watch" or auto_command.startswith("watch "):
        return handle_watch(command)
    if auto_command == "us" or auto_command.startswith("us "):
        return handle_us(command)
    if auto_command == "panic" or auto_command.startswith("panic "):
        from telegram.commands.panic_cmd import handle_panic

        return handle_panic(command)
    if auto_command in ("점검", "briefing"):
        import threading

        from telegram.daily_reviewer import run_daily_briefing

        threading.Thread(target=run_daily_briefing, name="daily-briefing", daemon=True).start()
        return "[점검] AI 시스템 점검 브리핑 생성 중… (실제 복기·기록 데이터 수집 → Gemini, 약 1~3분)"
    drive_head = command.strip().lstrip("/")
    if (
        drive_head == "드라이브적용"
        or drive_head.startswith("드라이브적용 ")
        or drive_head == "드라이브 적용"
        or drive_head.startswith("드라이브 적용 ")
        or auto_command == "driveapply"
        or auto_command.startswith("driveapply ")
        or auto_command == "drive apply"
        or auto_command.startswith("drive apply ")
    ):
        from telegram.commands.drive_apply_cmd import handle_drive_apply

        return handle_drive_apply(command)
    if auto_command == "고도화" or auto_command.startswith("고도화 ") or auto_command == "elevate" or auto_command.startswith("elevate "):
        from telegram.commands.elevate_cmd import handle_elevate

        raw = command.strip().lstrip("/")
        if raw.lower().startswith("elevate"):
            raw = "고도화" + raw[7:]
        return handle_elevate(raw)
    if auto_command.split(" ", 1)[0] == "gitpush":
        from telegram.commands.git_cmd import handle_gitpush

        return handle_gitpush(command)
    if auto_command.split(" ", 1)[0] in ("변경이력", "changelog"):
        from telegram.commands.changelog_cmd import handle_changelog

        return handle_changelog(command)
    if auto_command.split(" ", 1)[0] in ("복기", "review"):
        from telegram.commands.review_cmd import handle_review

        return handle_review(command)
    if auto_command.split(" ", 1)[0] in ("weight", "weights", "setweight"):
        from telegram.commands.weight_cmd import handle_weight

        return handle_weight(command)
    if auto_command.split(" ", 1)[0] in ("params", "param", "setparam"):
        from telegram.commands.params_cmd import handle_params

        return handle_params(command)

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

    if lower_command.startswith("trst "):
        parts = command.split()
        if len(parts) != 3:
            return "사용법: trst {고점대비하락률} {최소발동수익률} (예: trst 3.5 5)"
        return handle_trst(parts[1], parts[2])

    if lower_command.startswith("gdcrs "):
        rest = command[6:].strip()
        lower_rest = rest.lower()

        if lower_rest == "list":
            return handle_gdcrs_list()

        if lower_rest == "clear":
            return handle_gdcrs_clear()

        if lower_rest.startswith("intv "):
            parts = rest.split()
            if len(parts) != 3:
                return "사용법: gdcrs intv {단기} {장기} (예: gdcrs intv 5 20)"
            return handle_gdcrs_intv(parts[1], parts[2])

        if lower_rest.startswith("add "):
            parts = rest.split()
            if len(parts) != 3:
                return "사용법: gdcrs add {종목코드|종목명} {금액} (예: gdcrs add 삼성전자 100000)"
            return handle_gdcrs_add(parts[1], parts[2])

        if lower_rest.startswith("remove "):
            display_no = rest[len("remove "):].strip()
            if not display_no:
                return "사용법: gdcrs remove {번호} (예: gdcrs remove 1)"
            return handle_gdcrs_remove(display_no)

    if lower_command.startswith("jggs "):
        rest = command[5:].strip()
        lower_rest = rest.lower()

        if lower_rest == "list":
            return handle_jggs_list()

        if lower_rest == "clear":
            return handle_jggs_clear()

        if lower_rest == "test":
            return handle_jggs_test()

        if lower_rest.startswith("remove "):
            display_no = rest[len("remove "):].strip()
            if not display_no:
                return "사용법: jggs remove {일련번호} (예: jggs remove 1)"
            return handle_jggs_remove(display_no)

        if lower_rest.startswith("add "):
            add_rest = rest[4:].strip()
            add_match = re.match(r"^(\S+)\s+(.+)$", add_rest, re.DOTALL)
            if not add_match:
                return (
                    "사용법: jggs add {조건식번호} {명령어} "
                    "(예: jggs add 0 buy ( ) max 100000)"
                )
            return handle_jggs_add(add_match.group(1), add_match.group(2))

    recm_parts = command.split()
    recm_head = recm_parts[0].lower() if recm_parts else ""
    if recm_head in ("recmchart", "recmsd", "recmtotal"):
        sub = recm_parts[1].lower() if len(recm_parts) >= 2 else ""
        if sub == "help":
            return handle_recm_help(" ".join(recm_parts[2:]) or None)
        if recm_head == "recmsd":
            return handle_recmsd(recm_parts[1:])
        if recm_head == "recmtotal":
            return handle_recmtotal(recm_parts[1:])
        if sub == "perf" and len(recm_parts) == 2:
            return handle_recm_perf()
        if sub == "bt" and 3 <= len(recm_parts) <= 5:
            return handle_recm_bt(recm_parts[2], recm_parts[3:])
        if not 2 <= len(recm_parts) <= 4 or sub in ("perf", "bt"):
            return (
                "사용법: recmchart {조건식번호} [최대종목수] [눌림|추세] (예: recmchart 0, recmchart 0 20 추세)\n"
                "  recmchart perf · recmchart bt {조건식번호} [종목수] [눌림|추세] · recmchart help"
            )
        return handle_recmchart(recm_parts[1], recm_parts[2:])
    if recm_head == "recm":
        return RECM_LEGACY_NOTICE

    analyze_command = command[1:] if command.startswith("/") else command
    analyze_head, _, analyze_rest = analyze_command.partition(" ")
    analyze_head = analyze_head.lower()
    if analyze_head in ("analyze_pool", "anal_pool") and not analyze_rest:
        return handle_analyze_pool()
    if analyze_head in ("analyze", "anal"):
        analyze_args, news = pop_news_flag(analyze_rest.split())
        query = " ".join(analyze_args)
        return handle_analyze(query, news=news) if query else handle_analyze_holdings(news=news)

    if lower_command == "pick" or lower_command.startswith("pick "):
        return handle_pick(command.split()[1:])

    if lower_command.startswith("blacklist "):
        rest = command[10:].strip()
        lower_rest = rest.lower()
        if lower_rest == "list":
            return handle_blacklist_list()
        if lower_rest.startswith("add "):
            code = rest[4:].strip()
            if not code:
                return "사용법: blacklist add {종목코드|종목명} (예: blacklist add 삼성전자)"
            return handle_blacklist_add(code)
        if lower_rest.startswith("remove "):
            arg = rest[7:].strip()
            if not arg:
                return (
                    "사용법: blacklist remove {번호|종목코드|종목명}\n"
                    "  예: blacklist remove 1 · blacklist remove 005930 · blacklist remove 삼성전자"
                )
            return handle_blacklist_remove(arg)
        return (
            "사용법:\n"
            "  blacklist add {종목코드}\n"
            "  blacklist list\n"
            "  blacklist remove {번호|종목코드|종목명}"
        )

    if lower_command.startswith("cooldown "):
        value = command[9:].strip()
        if not value:
            return "사용법: cooldown {시간} (예: cooldown 24, cooldown 0)"
        return handle_cooldown(value)

    if lower_command.startswith("mxhold "):
        value = command[7:].strip()
        if not value:
            return "사용법: mxhold {개수} (예: mxhold 5, mxhold 0)"
        return handle_mxhold(value)

    if lower_command.startswith("time "):
        time_reply = handle_time_command(command)
        if time_reply is not None:
            return time_reply

    if lower_command.startswith("ccl pend"):
        ccl_reply = handle_ccl_command(command)
        if ccl_reply is not None:
            return ccl_reply

    if lower_command == "log" or lower_command.startswith("log "):
        return handle_log(command)

    if lower_command == "anss" or lower_command.startswith("anss "):
        return handle_anss(command)

    if lower_command == "ip":
        return handle_ip(command)

    if lower_command == "cond":
        return handle_cond()

    if lower_command == "stts":
        return handle_stts()

    if lower_command == "start stls":
        return handle_start_stls()

    if lower_command == "stop stls":
        return handle_stop_stls()

    if lower_command == "start trst":
        return handle_start_trst()

    if lower_command == "stop trst":
        return handle_stop_trst()

    if lower_command == "start jggs":
        return handle_start_jggs()

    if lower_command == "start gdcrs":
        return handle_start_gdcrs()

    if lower_command == "stop gdcrs":
        return handle_stop_gdcrs()

    if lower_command == "start ddcrs":
        return handle_start_ddcrs()

    if lower_command == "stop ddcrs":
        return handle_stop_ddcrs()

    if lower_command == "stop jggs test":
        return handle_stop_jggs_test()

    if lower_command == "stop jggs":
        return handle_stop_jggs()

    # rank 명령어
    if lower_command == "rank":
        return handle_rank_menu()

    rank_cmd_match = re.match(
        r"^rank\s+([1-4])\s+cmd\s+(?:(\d+)\s+)?(.+)$",
        command.strip(),
        re.IGNORECASE | re.DOTALL,
    )
    if rank_cmd_match:
        rank_type, count_raw, command_template = rank_cmd_match.groups()
        if count_raw:
            try:
                count = int(count_raw)
            except ValueError:
                return "개수는 정수로 입력해 주세요."
        else:
            count = MAX_RANK_ITEMS
        return handle_rank_cmd(rank_type, count, command_template.strip())

    if lower_command.startswith("rank "):
        rank_type = command[5:].strip()
        if not rank_type.isdigit() or rank_type not in ["1", "2", "3", "4"]:
            return "사용법: rank {1~4} (예: rank 2)"
        return handle_rank(rank_type)

    if lower_command in ("sched", "schedule", "스케줄") or lower_command.startswith(
        ("sched ", "schedule ", "스케줄 "),
    ):
        parts = command.split()
        return handle_sched(parts[1:])

    if lower_command.startswith("rsv "):
        rest = command[4:].strip()
        lower_rest = rest.lower()

        if lower_rest == "list":
            return handle_rsv_list()

        if lower_rest.startswith("time "):
            time_rest = rest[5:].strip().split(None, 1)
            if len(time_rest) != 2:
                return "사용법: rsv time {번호} {HH:MM} (예: rsv time 1 10:30)"
            return handle_rsv_time(time_rest[0], time_rest[1])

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
            from utils.settings import get_login_renewal

            t = get_login_renewal()["time"]
            return f"토큰 갱신 시간이 {t}으로 설정되었습니다."
        else:
            return "시간 형식이 올바르지 않습니다. HH:MM 24시간 형식으로 입력하세요."

    # srch {종목코드|종목명}
    if lower_command.startswith("srch "):
        query = command[5:].strip()
        if not query:
            return "종목 코드 또는 종목명을 입력해 주세요. (예: srch 삼성전자)"
        from utils.stock_lookup import resolve_stk_cd
        from utils.stock_blacklist import trade_block_reason

        stk_cd, resolve_err = resolve_stk_cd(query)
        if resolve_err or not stk_cd:
            return resolve_err or "종목을 찾지 못했습니다."
        blocked = trade_block_reason(stk_cd)
        if blocked:
            return blocked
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

    if lower_command.startswith("buy "):
        return handle_buy(command)

    if lower_command == "sell" or lower_command.startswith("sell "):
        return handle_sell(command)

    if lower_command in ("report", "r"):
        return handle_report()

    # stts default 명령
    if lower_command == "stts default":
        from telegram.login_renewal import reset_renewal_settings
        from utils import session
        
        # 갱신 시간 기본값 복원
        reset_renewal_settings()
        
        # 세션 초기화
        session.clear_session()
        
        return "토큰 갱신 시각을 기본값으로 되돌리고 로그인 세션을 초기화했습니다. settings.json 매매 설정은 그대로입니다. 다시 로그인해 주세요."

    if lower_command == "help" or lower_command.startswith("help "):
        from telegram.commands.help_cmd import handle_help

        parts = command.split(maxsplit=1)
        rest = parts[1].split() if len(parts) > 1 else []
        return handle_help(rest)

    return None


def dispatch_message(text: str) -> str | None:
    """텔레그램 등 입력: 여러 줄이면 비어 있지 않은 줄을 위에서부터 순서대로 실행."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    if len(lines) == 1:
        return dispatch_command(lines[0])

    parts: list[str] = []
    handled = False
    for line in lines:
        result = dispatch_command(line)
        handled = handled or result is not None
        if result:
            parts.append(f"▶ {line}\n{result}")
    return "\n\n".join(parts) if parts else ("" if handled else None)
