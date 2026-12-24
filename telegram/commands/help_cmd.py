"""help [{명령}] — 전체 목록 또는 명령별 사용법."""

from __future__ import annotations

from trading.recm_guide import get_guide_sections

_SEP = "===================="

# dispatch.py 와 동기화 (명령 한 줄 = 한 항목, 섹션 제목은 […]: 형식)
FULL_HELP_LINES: list[str] = [
    "[1] AI-Stock 명령어 안내",
    "> 상세: help {명령} (예: help watch · help sched · help auto)",
    "> 재시작 없이 바로 쓰는 설정: sched · setweight · setparam · stts",
    "",
    "[로그인]:",
    "  login paper - 모의투자로 로그인 (연습용)",
    "  login real - 실전투자로 로그인 (실제 주문)",
    "  login renewal HH:MM - 매일 토큰 자동 갱신 시각 (예: login renewal 08:50)",
    "",
    "[조회·분석]:",
    "  srch {종목코드|종목명} - 종목 기본 정보 (현재가·상하한가 등). 예: srch 삼성전자",
    "  cond - 영웅문에 저장해 둔 조건식 번호·이름 목록",
    "  jggs add {조건식번호} {명령} - 그 조건에 종목이 들어오면 실행할 명령을 등록. 예: jggs add 0 buy ( ) max 100000 (max=금액 한도)",
    "  jggs list - 등록한 자동 명령 목록 (번호 1부터)",
    "  jggs remove {일련번호} - list 번호로 배정 삭제",
    "  jggs clear - 배정 전부 삭제",
    "  jggs test - 조건식 실시간 편입 목록만 보기 (장 시간에만, 종료: stop jggs test)",
    "  stop jggs test - jggs test 종료",
    "  start jggs - 편입되면 등록 명령을 자동 실행 (장 시간에만)",
    "  stop jggs - jggs 자동 실행 완전 종료",
    "  recmchart {조건식번호} [종목수] [눌림|추세] - 차트만 보고 추천 (거래량·이평·RSI·스토캐스틱, 기본 30종·눌림목)",
    "  recmsd {조건식번호} [종목수] [후보수] - 수급만 보고 추천 (analyze 9영역 점수순, 기본 후보 3개)",
    "  recmtotal {조건식번호} [종목수] [눌림|추세] [news] - 종합 추천. 실시간·테이프·진입밴드·세션·섹터과밀·유효시간 · Gemini(주문 없음). news=뉴스±30",
    "  recmchart perf - 예전에 뽑은 차트 추천이 5·10·20일 뒤 어땠는지 성적표",
    "  recmchart bt {조건식번호} [종목수] [눌림|추세] - 과거 1년으로 차트 추천을 되돌려 보기 (가중치 힌트)",
    "  recmchart help [항목] - 채점 기준 상세 (수급·거래량·차트·rsi·스토캐스틱·심층·ai·전략·시장·성과)",
    "  analyze(anal) {종목} [news] - 한 종목 수급·공매도 심층 리포트 (0~100점). 예: anal 삼성전자",
    "  anal [news] - 종목 없이 치면 보유 종목 전부 분석 → 추매/보유/매도 가이드 (최대 20종, 점수순)",
    "  ※ news - 최근 3일 뉴스·공시를 Gemini가 호재·악재(±30)로 점수. 종목별 1시간 캐시, 실패 시 0점",
    "  analyze_pool(anal_pool) - 보유 + 골든크로스 감시 종목을 한꺼번에 analyze",
    "  pick [조건식번호] [후보수] - 내일 살 후보 뽑기 (평일 21:00 자동, 기본 조건 0·후보 3)",
    "  pick on | off | status - 내일 후보 자동 실행 켜기/끄기/상태",
    "  pick am [on|off] - 오전 후보: 지금 시세·당일 수급으로 다시 채점 (평일 09:30 자동 · am만 치면 즉시 실행)",
    "  report 또는 r - 내 계좌 평가·보유·미체결 한눈에 보기",
    "  log [{일수}] - 체결 내역 CSV 받기 (생략=당일, 1=어제, 10=10일 전)",
    "  log sync - 키움 당일 체결과 CSV를 맞춰 누락·가격 보정",
    "  anss {일수} - 최근 N일 체결을 AI로 짧게 해설. 예: anss 3",
    "  점검 - AI 시스템 점검 브리핑 지금 받기 (매일 10:45 자동 · Gemini: 복기 개선 1건 + 개발 개선 1건 + 프롬프트)",
    "  고도화 [on|off|now|cancel] - 주기적으로 개선안 제안 → y면 코드 개발 시도 (기본 10분 · 별도: 고도화 on)",
    "  드라이브적용 [list|status|stop] - Drive 고도화 파일 중 미적용을 날짜순으로 읽어 적용",
    "  gitpush [메시지] | gitpush status - 소스 변경을 GitHub에 올리기 / 대기 상태 확인",
    "  변경이력 [개수|번호] - 프로그램이 바뀐 기록 보기 · 번호는 GitHub PR 우선 · 번호=상세 · 변경이력 diff {번호}=코드 차이 · scan=지금 변경 감지",
    "  복기 [일수] - 내 매매 성적표 (기본 30일: 승률·손익비(R:R)·전략·섹터 주도/순환매[11]·추천 점수대별)",
    "  ip - 이 PC/서버의 공인 IP",
    "",
    "[주문·자동매매]:",
    "  buy {종목} {수량} - 시장가 매수. 예: buy 삼성전자 10",
    "  buy {종목} max {금액} - 금액(max) 안에서 살 수 있는 만큼 시장가 매수",
    "  buy {종목} {수량} {지정가} - 지정가 매수",
    "  buy {종목} {수량} tick {틱} - 현재가보다 N틱 아래 지정가. tick(틱)=호가 단위. 예: buy 삼성전자 1 tick 10",
    "  buy {종목} max {금액} tick {틱} - 금액으로 수량 계산 후 N틱 지정가. tick(틱)",
    "  buy {종목} {수량} max {금액} tick {틱} - 수량+금액 한도+N틱 지정가. tick(틱)",
    "  buy {종목1},{종목2} … - 여러 종목 한 번에 매수. 예: buy 삼성전자,카카오 max 1000000",
    "  auto / auto buy - D+2 추정예수금 전액 · 조건 0 1 2 3 4. 최대예수금은 3분할, 평가 500만원 이하면 최대 7회(같은 종목은 하루 1회, 총점 70점 초과는 오전·오후 각 1회, 전량 매도 후 재진입 가능). 예: auto buy 3000000 0 1 2 3 4",
    "  auto score [0~100] - auto buy에 필요한 최소 종합 점수 (조회·변경). 예: auto score 50",
    "  auto trade [confirm|auto] - 자동 매수·매도 수동승인/자동집행 조회·변경 (모의투자는 항상 자동)",
    "  auto review - 보유 auto 종목을 Gemini가 장중 점검 (주문 없음 · 기본 11:00·14:00)",
    "  auto sell [종목] [news] - 팔지 진단 → y 시장가 (시세 최신성·매도예산 상한·Gemini 수량조정)",
    "  auto list - 자동 손절·익절 감시 종목 (손절·익절가, 유지 확인 시간)",
    "  auto guard - 연패 워밍업 가드 상태 (쿨다운 해제 후 축소 비중)",
    "  auto purge {종목} - 거래정지 등 강제 로컬 제외 (감시·분할·블랙리스트, 증권사 잔고는 유지)",
    "  auto del {종목코드} - 그 종목만 자동 청산 감시 끄기 (영구 제외는 blacklist)",
    "  auto frac [reset {종목코드}] - 3분할 매수·매도가 어디까지 갔는지 보기 / 초기화",
    "  sell all - 보유 전부 전량 시장가 매도",
    "  sell {종목} {수량} - 시장가 매도. 예: sell 삼성전자 5",
    "  sell {종목} - 그 종목 전량 시장가 매도",
    "  sell {종목1},{종목2} … - 여러 종목 일괄 매도 (수량 없으면 각 전량)",
    "  ccl pend - 미체결 주문 전부 취소",
    "  ccl pend {종목} - 그 종목 미체결만 취소",
    "  time {초} cancel - 매수 후 N초 안 체결되면 취소 (0=끄기)",
    "  time {초} market - 매수 후 N초 안 체결되면 호가 올려 재주문·시장가 전환",
    "  ※ 정규장 밖 주문 - 실전: NXT 프리(08:00~08:50)·애프터(15:30~20:00)는 지정가만(시장가→±2틱) / 모의: 15:40~16:00 시간외 종가",
    "  cooldown {시간} - 매도한 뒤 다시 사기 금지 시간 (시간 단위, 0=해제)",
    "  mxhold {개수} - 동시에 들고 있을 수 있는 종목 수 상한 (0=제한 없음)",
    "  blacklist add/list/remove - 절대 사지 않을 종목 명단",
    "",
    "[패닉 추매 panic]:",
    "  panic - 지금 시장이 투매형(반등 여지)인지 붕괴형(피해야)인지와 모드 확인",
    "  panic mode {block|review|approve} - 패닉장일 때 매수 정책. block=차단 / review=표시만(기본) / approve=[추가매수]만 y 후 매수",
    "  ※ 패닉장 종목은 auto buy·watch buy·recmtotal 등에 [추가매수]/[관찰]/[차단] 표시. approve 시 소액·타이트 손절",
    "  ※ 1주일 흐름 - 단발 급락·클라이맥스 + / 연쇄 폭락·완만 하락 - 로 배정·점수 보정",
    "  panic perf - 과거에 내린 패닉 판정이 1·5·20일 뒤 맞았는지",
    "  panic bt [조건식] [종목수] - 과거 급락일에 같은 판정을 돌린 백테스트",
    "",
    "[관심종목 watch]:",
    "  watch add | del {종목}[, …] - 내 관심종목 넣기/빼기 (로컬 저장)",
    "  watch list [그룹명] | clear - 목록·현재가 보기 / 전체 비우기",
    "  watch recm [그룹명] [news] - 조건 통과 종목만 종합 추천 (+ Gemini CIO 조언)",
    "  watch hygiene [그룹명] - AI가 정리 후보 제안 → y 하면 관심종목에서 삭제 (주문 없음)",
    "  watch analyze [그룹명] [news] - 관심 전 종목 점수 + 조건 통과 여부",
    "  watch buy {금액} [그룹명] [news] - 조건 통과·점수 높은 종목을 예산으로 매수 (3분할 · 같은 종목은 하루 1회 · 총점 70점 초과는 오전·오후 각 1회 · 자동 손절 연동)",
    "  watch sell [그룹명] [news] - 관심종목 중 보유분만 매도 진단 → y 하면 시장가 매도",
    "  watch groups - 영웅문 관심그룹 이름 목록",
    "  watch group {그룹명} - 그 HTS 그룹 종목·현재가. 예: watch group 관심종목",
    "  watch import {그룹명} - HTS 그룹을 로컬 관심종목으로 가져오기",
    "  [그룹명] - list/recm/analyze 등에 붙이면 로컬 대신 HTS 그룹 사용. 예: watch recm 지수 news",
    "  watch real [계좌] [noai] - 타사(한투 등) 수동 잔고 수익률·비중 (주문 없음). noai (AI 생략)",
    "  watch real anal {계좌} - 타사 점수+대응(창·테이프·세션·유효시간·재촉구·체류 시간·규모·예산·점수게이트·완화 청산) + Gemini",
    "  watch real {계좌} add|set|qty|del|list|clear - 타사 잔고 등록·수정·삭제",
    "",
    "[미국 주식 us] (국내 watch와 별도 · 지금은 조회·추천만):",
    "  us watch add {티커} [ND|NY|NA] - 미국 관심 등록. 예: us watch add NVDA",
    "  us watch del | list [그룹] | clear - 삭제·목록·초기화",
    "  us watch groups | group {그룹} | import {그룹} - 영웅문 미국 관심그룹",
    "  us watch quote [티커|그룹] - 미국 현재가",
    "  us watch recm [그룹] [news] - 미국판 종합 추천 (차트+대체수급+시황)",
    "  us watch analyze [그룹] [news] - 전 종목 채점 (자동 매매 없음)",
    "  ※ 미국은 국내 수급 TR이 없어 OBV·상대강도·거래량으로 대체. us buy/sell은 아직 없음",
    "",
    "[설정·스케줄]:",
    "  mkhr {시작} {종료} - 봇이 '장중'으로 보는 시간. 예: mkhr 9:30 15:00",
    "  tpr {익절%} - 익절 기준 %. 예: tpr 5 → +5%면 익절",
    "  slr {손절%} - 손절 기준 %. 예: slr 10 → -10%면 손절",
    "  trst {고점대비%} {최소발동%} - 변동성(ATR) 없을 때 쓸 트레일링 대체값 저장. 예: trst 3.5 5",
    "  start trst / stop trst - 트레일링 감시 시작/종료",
    "  gdcrs intv {단기} {장기} - 골든크로스에 쓸 분봉 간격. 예: gdcrs intv 5 20",
    "  gdcrs add {종목} {금액} - 골든크로스 나면 살 종목·예산 등록",
    "  gdcrs list / remove {번호} / clear - 목록·삭제·전체 삭제",
    "  start gdcrs / stop gdcrs - 골든크로스 자동 매수 감시 켜기/끄기",
    "  start ddcrs / stop ddcrs - 데드크로스 나면 전량 매도 감시 켜기/끄기",
    "  start stls / stop stls - 손절·익절(tpr/slr) 감시 켜기/끄기",
    "  weight - 종합 점수에서 수급·차트 등이 몇 %인지 보기",
    "  setweight flow=55 chart=25 … - 가중치 바로 바꾸기 (합계 100, 재시작 불필요)",
    "  setweight reset - 가중치 기본값으로",
    "  params [recm|market] - 채점에 쓰는 숫자 기준 조회",
    "  setparam {섹션.키} {값} - 그 숫자를 바로 변경. 예: setparam market.TREND_UP_PTS 12 · setparam reset",
    "  stts - 지금 적용 중인 설정 모음",
    "  stts default - 토큰 갱신 시각과 로그인 세션만 초기화 (매매 설정은 유지)",
    "  sched | sched list - 정기 작업 ON/OFF·시각 한눈에 보기",
    "  sched set {대상} {HH:MM} - 시각 바꾸기 (renewal·morning·pick·perf·briefing·gitsync·sell·real.계좌)",
    "  sched add|del sell|real.계좌 {HH:MM} · sched on|off {대상} · sched reset [{대상}]",
    "  rsv {HH:MM} {명령} | rsv list | rsv remove {번호|all} - 원하는 시각에 명령 예약 / 목록 / 취소",
    "",
    "[프로그램]:",
    "  power off - 프로그램 종료 (Oracle에선 systemd가 다시 띄울 수 있음)",
    "  halt - 클라우드 완전 정지 (autodeploy·재기동 차단, 로컬 전환용)",
    "  halt status | halt clear | unhalt - 정지 상태·재개",
    "  restart - 껐다 켜서 코드 반영 (약 10~20초)",
    "  autoreload | on | off - 파일 저장하면 자동 restart (별칭: devreload)",
    "  help [{명령}] - 이 목록 또는 한 명령만 자세히. 예: help sched",
    "",
    "[시세 상위 rank]:",
    "  rank - 메뉴 (거래대금·상승률·거래량·인기검색)",
    "  rank {1~4} - 해당 상위 20종목",
    "  rank {1~4} cmd [{개수}] {명령} - 상위 종목에 같은 명령 일괄. 예: rank 2 cmd buy () max 500000 (max=금액 한도)",
]


_ALIASES: dict[str, str] = {
    "스케줄": "sched",
    "schedule": "sched",
    "r": "report",
    "anal": "analyze",
    "analyze_pool": "analyze_pool",
    "anal_pool": "analyze_pool",
    "점검": "점검",
    "고도화": "고도화",
    "elevate": "고도화",
    "드라이브적용": "드라이브적용",
    "드라이브": "드라이브적용",
    "driveapply": "드라이브적용",
    "복기": "복기",
    "변경이력": "변경이력",
    "changelog": "변경이력",
    "devreload": "autoreload",
    "git": "gitpush",
    "frac": "auto",
    "st": "stts",
    "setparam": "setparam",
    "params": "params",
    "ccl": "ccl",
    "blacklist": "blacklist",
    "jggs": "jggs",
    "gdcrs": "gdcrs",
    "ddcrs": "ddcrs",
    "stls": "stls",
    "trst": "trst",
    "rank": "rank",
    "rsv": "rsv",
    "pick": "pick",
    "panic": "panic",
    "auto": "auto",
    "watch": "watch",
    "us": "us",
    "sell": "sell",
    "buy": "buy",
    "login": "login",
    "recm": "recmchart",
}


def full_help() -> str:
    return "\n".join(FULL_HELP_LINES)


def _canonical(topic: str) -> str:
    t = topic.strip().lower()
    parts = t.split()
    if not parts:
        return t
    first = _ALIASES.get(parts[0], parts[0])
    if len(parts) == 1:
        return first
    return first + " " + " ".join(parts[1:])


def _prefix(line: str) -> str:
    s = line.strip()
    if " - " in s:
        s = s.split(" - ", 1)[0]
    return s.lower()


def _matches(line: str, topic: str) -> bool:
    if not line.startswith("  ") or line.startswith("  ※"):
        return False
    prefix = _prefix(line)
    parts = topic.lower().split()
    head = parts[0]
    if head in ("analyze", "anal"):
        return "analyze" in prefix or prefix.startswith("anal")
    if head == "auto":
        return prefix.startswith("auto")
    if head == "watch":
        if len(parts) > 1:
            sub = " ".join(parts[1:])
            return prefix.startswith(f"watch {sub}") or prefix.startswith(topic.lower())
        return prefix.startswith("watch") or prefix.startswith("[그룹명]")
    if head == "us":
        return prefix.startswith("us ")
    if head == "jggs":
        return "jggs" in prefix
    if head == "gdcrs":
        return "gdcrs" in prefix or prefix.startswith("start gdcrs") or prefix.startswith("stop gdcrs")
    if head == "ddcrs":
        return "ddcrs" in prefix or prefix.startswith("start ddcrs") or prefix.startswith("stop ddcrs")
    if head == "stls":
        return "stls" in prefix
    if head == "trst":
        return "trst" in prefix
    if head == "recmchart" or head == "recmsd" or head == "recmtotal":
        return prefix.startswith(head)
    if head == "setweight" or head == "weight":
        return prefix.startswith("weight") or prefix.startswith("setweight")
    if head == "sched" or head == "스케줄":
        return prefix.startswith("sched")
    if head == "점검":
        return prefix.startswith("점검")
    if head in ("고도화", "elevate"):
        return prefix.startswith("고도화") or prefix.startswith("elevate")
    if head in ("드라이브적용", "드라이브", "driveapply"):
        return prefix.startswith("드라이브적용") or prefix.startswith("드라이브 적용") or prefix.startswith("driveapply")
    if head == "복기":
        return "복기" in prefix
    if head == "변경이력":
        return "변경이력" in prefix
    if head == "autoreload" or head == "devreload":
        return prefix.startswith("autoreload")
    if len(parts) > 1:
        return prefix.startswith(topic.lower())
    return prefix.startswith(head) or prefix.split()[0] == head


def _collect_lines(topic: str) -> list[str]:
    canon = _canonical(topic)
    out: list[str] = []
    prev_match = False
    current_section: str | None = None
    sections_added: set[str] = set()
    for line in FULL_HELP_LINES:
        if line.endswith("]:") and line.startswith("["):
            current_section = line
            continue
        if line.startswith("  ※"):
            if prev_match:
                out.append(line)
            continue
        if _matches(line, canon):
            if current_section and current_section not in sections_added:
                out.append(current_section)
                sections_added.add(current_section)
            out.append(line)
            prev_match = True
        else:
            prev_match = False
    return out


def _module_extra(topic: str) -> str | None:
    head = _canonical(topic).split()[0]
    try:
        if head == "pick":
            from telegram.commands.pick_cmd import USAGE

            return USAGE
        if head == "panic":
            from telegram.commands.panic_cmd import USAGE

            return USAGE
        if head == "auto":
            from telegram.commands.auto_cmd import USAGE

            return USAGE
        if head == "watch" and "real" in topic.lower():
            from telegram.commands.watch_real_cmd import USAGE

            return USAGE
        if head == "watch":
            from telegram.commands.watch_cmd import USAGE

            return USAGE
        if head == "us":
            from telegram.commands.us_cmd import USAGE

            return USAGE
        if head == "복기":
            from telegram.commands.review_cmd import USAGE

            return USAGE
        if head == "변경이력":
            from telegram.commands.changelog_cmd import USAGE

            return USAGE
        if head == "setweight" or head == "weight":
            from telegram.commands.weight_cmd import USAGE

            return USAGE
        if head == "params" or head == "setparam":
            from telegram.commands.params_cmd import USAGE

            return USAGE
        if head == "sched":
            return (
                "사용법:\n"
                "  sched | sched list — ON/OFF·시각 전체 조회\n"
                "  sched on|off {대상} — 켜기/끄기\n"
                "    대상: renewal(토큰) · morning(오전후보) · pick(내일후보)\n"
                "          sell(매도진단) · real(타사점검) · perf(성과갱신)\n"
                "          briefing(AI브리핑) · gitsync(깃업로드)\n"
                "    ※ elevate(고도화)는 sched가 아니라 `고도화 on|off`\n"
                "    ※ real.계좌 단위 on/off 없음 → sched on|off real\n"
                "  sched set {대상} {HH:MM} — 시각 변경\n"
                "  sched add|del sell|real.계좌 {HH:MM} — 시각 추가/삭제\n"
                "  sched set briefing weekends on|off — 브리핑 주말 포함\n"
                "  sched set real mode anal|eval · sched set real.{계좌} mode …\n"
                "  sched reset [{대상}] — 기본값 복원"
            )
        if head == "autoreload":
            from telegram.commands.autoreload_cmd import handle_autoreload

            return handle_autoreload(["status"])
        if head == "rsv":
            return "사용법: rsv {HH:MM} {명령} | rsv once {HH:MM} {명령} | rsv time {번호} {HH:MM} | rsv list | rsv remove {번호|all}"
    except Exception:
        return None
    return None


def _suggest(topic: str) -> list[str]:
    t = topic.lower().split()[0]
    keys: set[str] = set()
    for line in FULL_HELP_LINES:
        if not line.startswith("  ") or line.startswith("  ※"):
            continue
        p = _prefix(line).split()[0]
        if p.startswith(t) or t in p:
            keys.add(p.split("|")[0].strip().split()[0])
    return sorted(keys)[:8]


def _wrap(title: str, body: str) -> str:
    return "\n".join(
        [
            _SEP,
            f"[1] {title}",
            _SEP,
            body,
            "",
            "> 전체 명령 목록: help",
        ],
    )


def handle_help(args: list[str]) -> str:
    if not args:
        return full_help()

    raw = " ".join(args).strip()
    lower = raw.lower()
    head = args[0].lower()

    if head in ("recmchart", "recmsd", "recmtotal"):
        sub = args[1] if len(args) > 1 else None
        if head == "recmchart":
            sections = get_guide_sections(sub)
            if not sections:
                return _wrap(
                    f"help {raw}",
                    "알 수 없는 항목입니다. help recmchart help — 항목: 수급·거래량·차트·rsi·스토캐스틱·심층·ai·전략·시장·성과",
                )
            return _wrap(f"help {raw}", "\n\n".join(sections))
        from telegram.commands.recm_cmd import SD_USAGE, TOTAL_USAGE, _USAGE

        lines = _collect_lines(head)
        extra = SD_USAGE if head == "recmsd" else TOTAL_USAGE if head == "recmtotal" else _USAGE
        body = "\n".join(lines) + ("\n\n" + extra if lines else extra)
        return _wrap(f"help {head}", body)

    if head == "help":
        return full_help()

    topic = _canonical(raw)
    lines = _collect_lines(topic)
    extra = _module_extra(raw)

    if not lines and not extra:
        hints = _suggest(raw)
        hint = f"\n* 비슷한 명령: {', '.join(hints)}" if hints else ""
        return "\n".join(
            [
                _SEP,
                "[1] help — 명령을 찾을 수 없음",
                _SEP,
                f"* 입력: {raw}{hint}",
                "> 예: help sched · help watch · help recmchart 수급",
                "> 전체: help",
            ],
        )

    body_parts = []
    if lines:
        body_parts.append("\n".join(lines))
    if extra:
        body_parts.append(extra)
    return _wrap(f"help {raw}", "\n\n".join(body_parts))