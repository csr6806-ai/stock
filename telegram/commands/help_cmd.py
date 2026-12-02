"""help [{명령}] — 전체 목록 또는 명령별 사용법."""

from __future__ import annotations

from trading.recm_guide import get_guide_sections

_SEP = "===================="

# dispatch.py 와 동기화 (명령 한 줄 = 한 항목, 섹션 제목은 […]: 형식)
FULL_HELP_LINES: list[str] = [
    "[1] AI-Stock 사용 가능한 명령어 목록",
    "",
    "[로그인] 관련:",
    "  login paper - 모의투자 계정으로 로그인",
    "  login real - 실전투자 계정으로 로그인",
    "  login renewal HH:MM - 토큰 갱신 시간 설정 (예: login renewal 08:50)",
    "",
    "조회 관련:",
    "  srch {종목코드|종목명} - 종목 기본 정보 (예: srch 삼성전자)",
    "  cond - 내 조건식 목록 조회",
    "  jggs add {조건식번호} {명령} - 조건검색 결과용 명령 배정 (예: jggs add 0 buy ( ) max 100000)",
    "  jggs list - 배정 목록 (일련번호 1부터, 조건식번호 별도 표시)",
    "  jggs remove {일련번호} - 배정 삭제 (jggs list 기준)",
    "  jggs clear - 배정 목록 전체 비우기",
    "  jggs test - 조건식 실시간 목록 (mkhr 장 시간만, stop jggs test 로 종료)",
    "  stop jggs test - jggs test 완전 종료",
    "  start jggs - 편입 시 jggs 등록 명령 자동 실행 (mkhr 장 시간만, 장外 정지)",
    "  stop jggs - jggs 완전 종료",
    "  recmchart {조건식번호} [최대종목수] [눌림|추세] - 차트 추천: 거래량·이평 정배열·RSI·스토캐스틱 4개 항목 채점·시장 보정 (기본 30종목·눌림목)",
    "  recmsd {조건식번호} [최대종목수] [후보수] - 수급 분석 추천: 검색 종목 전체 analyze(9개 영역) 종합 점수순 (기본 30종목·후보 3개)",
    "  recmtotal {조건식번호} [최대종목수] [눌림|추세] [news] - 종합 추천: 수급55%+차트25%+섹터5%+시황5%+유동성5%+재료5% 가중 통합 (본점<65 섹터½ Guard, Panic 50점 상한) (기본 30종목·상위 3개, news = AI ±30·악재 0점 차단)",
    "  recmchart perf - 과거 recmchart 추천의 5·10·20거래일 수익률·항목별 예측력(IC) 집계",
    "  recmchart bt {조건식번호} [종목수] [눌림|추세] - 과거 1년 백테스트 (항목별 IC·가중치 제안, 기본 20종목)",
    "  recmchart help [수급|거래량|차트|rsi|스토캐스틱|심층|ai|전략|시장|성과] - 추천 채점 기준·기능 상세",
    "  analyze(anal) {종목코드|종목명} [news] - 수급·공매도 심층 리포트 (주포 포지션·외인·기관·수급 주체·개인 매물대·외국인 지분·프로그램·공매도·대차·신용 9개 영역, 0~100점, 예: anal 삼성전자)",
    "  anal [news] (종목 없이) - 보유 종목 전체 분석: 보유 수량·평단·수익률·손익·비중 + 수급 점수 → 추매 1/3·2/3·3/3 / 보유 / 1/3·2/3·전량 매도, 내 평단 vs 주포 평단 (최대 20종목, 점수순)",
    "  ※ news 옵션 - 최근 3일 뉴스·공시를 AI(Gemini)가 호재·악재 점수(±30)로 평가해 합성 + [AI 뉴스·공시 분석] 패널 (종목별 1시간 캐시, 실패 시 0점)",
    "  analyze_pool(anal_pool) - 보유 종목 + gdcrs 감시 종목 전체 analyze (최대 20종목, 점수순)",
    "  pick [조건식번호] [후보수] - 내일의 매수 후보 (평일 21:00 자동, 기본 조건식 0·후보 3개)",
    "  pick on | off | status - 내일의 매수 후보 자동 실행 켜기/끄기/설정 확인",
    "  pick am [on | off] - 오전 매수 후보: 조건검색 종목을 그 시점 시세·당일 수급으로 새로 채점해 매수 추천·관망·제외 (전날 목록 비교 없음, 평일 09:30 자동, am 단독은 지금 실행)",
    "  report 또는 r - 계좌 평가·보유 종목·미체결(ka10075) 조회",
    "  log [{일수}] - 체결 CSV 전송 (생략/0=당일, 1/-1=어제, 10/-10=10일 전)",
    "  log sync - 키움 당일 체결(ka10076) 기준으로 당일 CSV 보정 (누락 매수·매도 복구 · 실제 체결가, 장 마감 후면 정리 블록 갱신)",
    "  anss {일수} - 최근 N일(당일 포함) 체결 CSV Google AI 분석 (예: anss 3)",
    "  점검 - AI 시스템 점검 브리핑 즉시 실행 (주말 포함 매일 10:00 자동: 매매 복기 고도화 1건 + 개발·운영 개선(버그·개발 효율·공통화·설정값 분리) 1건 + 개발 프롬프트)",
    "  고도화 [on|off|now|cancel] - 15분마다 AI 개선 1건 제안(시스템·매매 교대) · y/승인 시 Gemini 자동 패치·테스트 · 기본 OFF (고도화 on 으로 시작)",
    "  gitpush [커밋메시지] | gitpush status - 소스 변경을 GitHub(csr6806-ai/stock, main)에 보안 검사 후 커밋·푸시 / 업로드 대기 확인",
    "  변경이력 [개수|번호] - 프로그램 수정 이력 요약(최신 순) · 번호로 상세(요약·상세·변경 파일 +/-줄) · 변경이력 diff {번호} 코드 diff 파일 · 변경이력 scan 지금 변경 감지",
    "  복기 [일수] - 매매 복기 (기본 30일): 청산 건별 손익·승률·손익비·전략별·청산 사유별·베스트/워스트 + 추천·판단 성과(종합 점수 구간·출처·대응 액션별 5/10/20일 수익률)",
    "  ip - 이 프로그램 실행 환경의 공인 IP 조회",
    "",
    "주문 관련:",
    "  buy {종목코드|종목명} {수량} - 시장가 매수 (예: buy 삼성전자 10)",
    "  buy {종목코드|종목명} max {금액} - 금액 한도 내 시장가 매수",
    "  buy {종목코드|종목명} {수량} {지정가} - 지정가 매수",
    "  buy {종목코드|종목명} {수량} tick {틱} - N틱 아래 지정가 (예: buy 삼성전자 1 tick 10)",
    "  buy {종목코드} max {금액} tick {틱} - 금액만큼 수량 계산 후 N틱 지정가",
    "  buy {종목코드} {수량} max {금액} tick {틱} - 수량 지정 + N틱 지정가",
    "  buy {종목1},{종목2} {수량} / buy {종목1} {수량}, {종목2} {수량} - 여러 종목 일괄 매수 (인자 없는 종목은 뒤 종목 인자 적용, 예: buy 삼성전자,카카오 max 1,000,000)",
    "  auto buy {투자금액} [조건식번호] [news] - recmtotal 총점 60점↑ 종목을 점수 순위대로 3분할 매수(조건식 0,1,2 = 복수 조건 종목 합집합, 현재가+2틱 지정가, 실행마다 종목별 타겟 예산의 1/3, 체결 확인 후 단계 기록, 3/3 완료 종목 차단) + 손절가 자동 감시 · 시황 게이트: 소속 시장 Panic 차단·Bear 비중 50% (mkhr 장 시간, D+2 예수금 확인, 예: /auto buy 1000000, news = AI 뉴스 ±30·치명적 악재 매수 차단)",
    "  auto sell [종목코드|종목명] [news] - 보유 종목 듀얼 트랙(익절·위험 각 100점) 진단 → [FULL] 한 트랙 70점 이상 · 절대 손절(-5%·위험 40↑) · 최후 손절선 -8% · 최종 익절선 +20%는 3/3 전량, [2/3] 60~69점 누적 2/3, [1/3] 50~59점 누적 1/3(1차 매도 직전 보유 기준, 이미 판 수량은 빼고 차이만 매도·목표 달성 시 추가 매도 없음, 최소 1주)를 y/yes 승인 시 시장가 매도 (일부 매도 시 잔여 수량 손절 감시 유지, n 취소, 5분 미입력 자동 취소, news = AI 뉴스 악재 점수만큼 위험 가산)",
    "  auto list - 자동 청산 종목 (보유 전 종목 자동 등록 · ATR 손절·하한 −7%·1/2차 익절·트레일링)",
    "  auto del {종목코드} - 자동 청산 해제 (보유 중이면 1분 내 재등록 → 영구 제외는 blacklist)",
    "  auto frac [reset {종목코드}] - 3분할 매수·매도 진행률 조회 (config/data/fractional_state.json) · 종목 상태 초기화",
    "",
    "패닉 추매 검토 (panic):",
    "  panic - 현재 모드 + 시장별 패닉 성격 (투매형=반등 기회 / 추세 붕괴형=회피 / 혼합형, 반등 점수 0~100)",
    "  panic mode {block|review|approve} - Panic 시장 매수 정책: block 기존 차단 / review(기본) 판정만 노출·주문 없음 / approve [ADD] 종목만 y 승인 후 매수(5분)",
    "  ※ Panic 시장 종목은 auto buy·watch buy·recmtotal·recmchart·anal 리포트에 '패닉 추매 검토' ([ADD] 추매 승인 · [WATCH] 관망 · [BLOCK] 추매 금지) 표시 — 조건: 투매형 패닉 + 상대 강도(당일·5일 모두 지수보다 선방) + 지지선(주포 평단·POC·MA120 -3~+2%) + 개별 악재 아님(당일·5일), 배정 30%(반등 70↑ 50%), 손절 max(당일 저가 -1%, 평단 × 93%)",
    "  ※ 1주일 흐름 반영: 단발성 급락 +10 · 며칠 하락 후 폭락(투매 클라이맥스) +10 · 연쇄 폭락 -10(배정 30% 상한) · 급락 없는 연속 하락 -10 · 종목 5일 연속 하락 -10%↓에 투매 거래량 없으면 관망",
    "  panic perf - 기록된 판정(logs/panic/panic_review.csv)의 1·5·20거래일 수익률 (판정별)",
    "  panic bt [조건식번호] [종목수] - 과거 1년 지수 -3% 급락일 판정 백테스트 → 5·20거래일 수익률 (생략 시 보유 종목)",
    "",
    "관심종목 (watch):",
    "  watch add | del {종목명|코드}[, …] - 관심종목 추가(키움 시세로 종목 확인)·삭제 (config/data/watchlist.json)",
    "  watch list [그룹명] | clear - 등록 종목·등록일·현재가 / 전체 초기화",
    "  watch recm [그룹명] [news] - 관심종목만 조건검색(골든크로스·눌림목·거래량 급증·RSI 과매도 탈출) 통과 종목 recmtotal 추천",
    "  watch analyze [그룹명] [news] - 관심종목 전 종목 recmtotal 채점 + 조건 통과 여부",
    "  watch buy {투자금액} [그룹명] [news] - 관심종목 조건 통과·60점↑ 종목 3분할 순차 매수 (auto buy 와 같은 시황 게이트·비중 20%·추매 검증·자동 손절)",
    "  watch sell [그룹명] [news] - 보유 중인 관심종목만 듀얼 트랙 매도 진단 → y/n 승인 후 시장가 매도",
    "  watch groups - 영웅문(HTS·MTS) 관심그룹 목록 + 그룹별 종목 실시간 조회 (ka01300·ka01301)",
    "  watch group {그룹명} - 그 그룹 종목 리스트·현재가 (예: watch group 관심종목)",
    "  watch import {그룹명} - 영웅문 관심그룹 종목을 관심종목에 추가 (예: watch import 지수)",
    "  [그룹명] 을 붙이면 로컬 관심종목 대신 영웅문 관심그룹을 실시간 조회 (예: watch recm 지수 news)",
    "  watch real [계좌] [noai] - 타사 계좌(한투·삼증 등) 계좌 정보: 실시간 수익률·비중 + AI 계좌 종합 점검(쏠림·손실 리스크·기계적 조언) (예: watch real 한투, noai 는 AI 생략, 주문 없음) · 장중 자동: 한투 10·12·14시 / 삼증 11·13·15시",
    "  watch real anal {계좌} - 계좌 분석: 종목별 종합 점수 + 수익률 우선 대응 액션(-8% 전량 손절·+20% 전량 익절·강력 보유·비중 축소) + AI 매매 실행 지시 3줄",
    "  watch real {계좌} add {종목} {수량} {평단} | set {종목} {수량} {평단} | qty {종목} {수량} | del {종목} | list | clear - 잔고 add·정정(set/qty)·삭제",
    "",
    "미국 주식 (us · 국내 watch 와 분리 · Phase 1~2 조회·추천):",
    "  us watch add {티커} [ND|NY|NA] - 로컬 등록 (예: us watch add NVDA)",
    "  us watch del | list [그룹명] | clear - 삭제·목록·초기화 (config/data/us_watchlist.json)",
    "  us watch groups | group {그룹} | import {그룹} - 영웅문 Global 미국 관심그룹 (usa20200·usa20201)",
    "  us watch quote [티커|그룹] - 현재가 (usa20100)",
    "  us watch recm [그룹명] [news] - 국내 watch recm 과 동일 공식 (차트30%+수급대체70%+시황·섹터)",
    "  us watch analyze [그룹명] [news] - 전 종목 채점 (자동매매 없음)",
    "  [그룹명] 을 붙이면 로컬 대신 영웅문 미국 관심그룹을 실시간 조회 (예: us watch recm Tech)",
    "  ※ 수급=OBV·상대강도·거래량 대체(미국 투자자 TR 없음) · us buy/sell 은 Phase 3",
    "  sell all - 보유 종목 전부 전량 시장가 매도",
    "  sell {종목코드|종목명} {수량} - 시장가 매도 (예: sell 삼성전자 5)",
    "  sell {종목코드|종목명} - 보유 수량 전량 시장가 매도",
    "  sell {종목1},{종목2} [수량] / sell {종목1} {수량}, {종목2} {수량} - 여러 종목 일괄 매도 (수량 생략 시 각 종목 전량)",
    "  ccl pend - 미체결 전체 취소",
    "  ccl pend {종목코드|종목명} - 해당 종목 미체결만 취소 (예: ccl pend 삼성전자)",
    "  time {초} cancel - 매수 후 미체결 시 취소 (0=비활성)",
    "  time {초} market - 매수 후 미체결 시 호가↑ 재주문·시장가 (동시호가·시간외 종가 시간대는 체결 대기)",
    "  ※ 정규장 외 주문 자동 전환 - 실전: NXT 프리마켓 08:00~08:50·애프터마켓 15:30~20:00 (지정가만 → 시장가는 현재가 ±2틱 지정가) / 모의: 15:40~16:00 KRX 시간외 종가 (모의투자는 NXT 미지원)",
    "  cooldown {시간} - 매도 후 재매수 금지 시간(시간, 0=해제)",
    "  mxhold {개수} - 보유 종목 수 상한(0=제한 없음, 신규 종목 매수에 적용)",
    "  blacklist add/list/remove - 종목 블랙리스트 (매매·종목 기능 제외)",
    "",
    "[설정] 관련:",
    "  mkhr {시작} {종료} - 장 시간 설정 (예: mkhr 9:30 15:00)",
    "  tpr {익절%} - 익절 기준 설정 (예: tpr 5 → +5% 도달 시 익절)",
    "  slr {손절%} - 손절 기준 설정 (예: slr 10 → -10% 도달 시 손절)",
    "  trst {고점대비%} {최소발동%} - 트레일링 스탑 설정 (예: trst 3.5 5)",
    "  start trst - 보유 종목 트레일링 스탑 감시 (mkhr 장 시간, WebSocket 0B)",
    "  stop trst - 트레일링 스탑 감시 종료",
    "  gdcrs intv {단기} {장기} - 골든/데드크로스 분봉 (1~60, 예: gdcrs intv 5 20)",
    "  gdcrs add {종목코드|종목명} {금액} - 골든크로스 감시 종목 추가",
    "  gdcrs list - 골든크로스 종목 목록 (번호는 조회 시 1부터)",
    "  gdcrs remove {번호} - 목록에서 삭제 (gdcrs list 기준 번호)",
    "  gdcrs clear - 골든크로스 목록 전체 비우기",
    "  start gdcrs - 골든크로스 감시 및 자동 매수 시작",
    "  stop gdcrs - 골든크로스 모니터링 중지",
    "  start ddcrs - 보유 종목 데드크로스 감시 및 전량 매도",
    "  stop ddcrs - 데드크로스 모니터링 중지",
    "  start stls - 스탑로스/익절 모니터링 시작",
    "  stop stls - 스탑로스/익절 모니터링 중지",
    "  weight - 종합 점수 가중치 현재 값 (수급·차트·섹터·시황·유동성·재료)",
    "  setweight flow=55 chart=25 sector=5 market=5 liquidity=5 event=5 - 가중치 즉시 변경 (재시작 불필요, 일부만 입력 가능, 합계 100 검증)",
    "  setweight reset - 가중치 기본값 복원",
    "  params [recm|market] - 채점 임계값 조회 (config/data/scoring_params.json)",
    "  setparam {섹션.키} {값} - 임계값 즉시 변경 (예: setparam market.TREND_UP_PTS 12, 재시작 불필요) · setparam reset [섹션]",
    "  stts - 현재 설정값 확인",
    "  stts default - 모든 설정을 기본값으로 복원",
    "  sched | sched list - 정기 스케줄 8종·rsv·mkhr 요약 조회",
    "  sched set {대상} {HH:MM} - 시각 변경 (renewal·morning·pick·perf·briefing·gitsync·sell·real.계좌)",
    "  sched add|del sell|real.계좌 {HH:MM} · sched on|off {대상} · sched reset [{대상}]",
    "  rsv {HH:MM} {명령} | rsv time {번호} {HH:MM} | rsv list | rsv remove {번호|all}",
    "",
    "프로그램:",
    "  power off - 프로그램 종료",
    "  restart - 프로그램 종료 후 재기동 (수정한 코드 반영, 약 10~20초)",
    "  autoreload | autoreload on | off - 소스 변경 시 자동 restart (main.py 감독 실행 시, 별칭 devreload)",
    "  help [{명령}] - 전체 목록 또는 명령별 사용법 (예: help sched, help watch)",
    "",
    "상위 종목 조회:",
    "  rank - 상위 종목 메뉴 표시",
    "  rank {1~4} - 상위 20개 조회 (1:거래대금, 2:상승률, 3:거래량, 4:인기검색)",
    "  rank {1~4} cmd [{개수}] {명령} - 순위 종목 명령 일괄 (개수 생략 시 20, 예: rank 2 cmd buy () max 500000)",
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
                "  sched | sched list — 전체 조회\n"
                "  sched set {대상} {HH:MM}\n"
                "  sched add|del sell|real.계좌 {HH:MM}\n"
                "  sched on|off {대상} · sched reset [{대상}]"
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