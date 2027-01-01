/** 웹 대시보드에 보이는 영어 코드·약어를 쉬운 한글로 바꾼다. */

const CATEGORY_LABELS: Record<string, string> = {
  BUY: "매수",
  SELL: "매도",
  STOP: "손절",
  TAKE: "익절",
  GUARD: "차단",
  SCHEDULE: "일정",
  RECOMMEND: "추천",
  DEPLOY: "배포",
  ERROR: "오류",
  INFO: "안내",
  CHANGE: "변경",
};

const BOT_LABELS: Record<string, string> = {
  active: "가동 중",
  running: "가동 중",
  on: "가동 중",
  ok: "가동 중",
  inactive: "멈춤",
  stopped: "멈춤",
  off: "멈춤",
  failed: "오류 중단",
  unknown: "상태 모름",
  unavailable: "조회 불가",
};

const POSITION_STATUS_LABELS: Record<string, string> = {
  held: "보유",
  pending: "체결 대기",
  deferred: "매도 보류",
  external: "외부 보유",
  waiting: "대기 중",
  active: "감시 중",
};

const STAGE_LABELS: Record<number, string> = {
  0: "익절 전",
  1: "1차 익절",
  2: "2차 익절",
};

const WARNING_LABELS: Record<string, string> = {
  "SUPABASE_SERVICE_ROLE_KEY 미설정": "저장소 연결 키가 없습니다",
  "supabase:overview 스냅샷 없음 — 워커 sync 필요": "개요 기록이 아직 없습니다. 동기화가 필요합니다",
  "supabase:positions 스냅샷 없음": "보유 기록이 아직 없습니다",
  "supabase:analytics 스냅샷 없음": "분석 기록이 아직 없습니다",
  "supabase:review 스냅샷 없음": "복기 기록이 아직 없습니다",
  "supabase:quant_lab 스냅샷 없음": "전략 검증 기록이 아직 없습니다",
  "supabase:signal_tags 스냅샷 없음": "신호 기록이 아직 없습니다",
  "supabase:us_sectors 스냅샷 없음": "미국 섹터 기록이 아직 없습니다",
  "overview 스냅샷 없음": "개요 기록이 없습니다",
  "positions 스냅샷 없음": "보유 기록이 없습니다",
  "analytics 스냅샷 없음": "분석 기록이 없습니다",
  "review 스냅샷 없음 — 워커 sync 필요": "복기 기록이 없습니다. 동기화가 필요합니다",
  "control_commands 조회 실패": "제어 기록을 불러오지 못했습니다",
  empty: "",
  "refresh failed": "새로고침에 실패했습니다",
  "Failed to fetch": "연결에 실패했습니다",
  unauthorized: "로그인이 필요합니다",
  "invalid json": "요청 형식이 올바르지 않습니다",
  "command not allowed": "허용되지 않은 명령입니다",
  "candidate_id 필요": "후보를 지정해 주세요",
  "invalid credentials": "비밀번호가 올바르지 않습니다",
};

const QUANT_PARAM_LABELS: Record<string, string> = {
  us_sector_weight_morning: "오전 미국 섹터 비중",
  us_sector_weight_pick: "익일 미국 섹터 비중",
  max_gap_excess_pct: "갭 과열 한도",
  lag_bonus_pts: "지연 추격 가산",
  tailwind_bonus_high: "순풍 가산",
};

const DEFER_PRIORITY_LABELS: Record<string, string> = {
  P0: "긴급(손절 우선)",
  P0_EMERGENCY: "긴급(손절 우선)",
  P1_NORMAL: "일반 매도",
  P2_REBALANCE: "리밸런싱(후순위)",
  high: "높음",
  medium: "보통",
  low: "낮음",
  urgent: "긴급",
};

const DEFER_REASON_LABELS: Record<string, string> = {
  trailing: "추적 손절",
  hard_stop: "절대 손절",
  soft_exit_escalate: "긴급 손절",
  rebalance: "리밸런싱",
  take_profit: "익절",
  stop: "손절",
  take: "익절",
  hard_floor: "하한 손절",
  budget: "매도한도",
};

const SIGNAL_TAG_LABELS: Record<string, string> = {
  EVENT_TAILWIND_BUY: "이벤트 순풍 매수",
  US_LAG_CATCHUP: "미국 지연 추격",
  KR_LEADER_DECOUPLING: "국내 주도주 이탈",
  SUPER_RISK_ON: "강한 위험선호",
  US_GAP_OVEREXTENDED: "미국 갭 과열",
  PRE_EVENT: "이벤트 직전",
  "PRE_EVENT_*": "이벤트 직전",
  RISK_OFF: "위험회피",
};

function mapped(table: Record<string, string>, value: string | undefined, fallback: string): string {
  const raw = String(value || "").trim();
  if (!raw) return fallback;
  return table[raw] || table[raw.toLowerCase()] || table[raw.toUpperCase()] || fallback;
}

export function categoryLabel(value: string | undefined): string {
  const raw = String(value || "").trim();
  if (!raw) return "-";
  return CATEGORY_LABELS[raw.toUpperCase()] || "기타";
}

export function botStatusLabel(value: string | undefined): string {
  const raw = String(value || "").trim();
  if (!raw) return "상태 모름";
  if (/[가-힣]/.test(raw)) return raw;
  return BOT_LABELS[raw.toLowerCase()] || "상태 모름";
}

export function botIsOk(value: string | undefined): boolean {
  const label = botStatusLabel(value);
  return label === "가동 중";
}

export function positionStatusLabel(value: string | undefined): string {
  const raw = String(value || "").trim();
  if (!raw) return "-";
  if (raw.startsWith("external:")) {
    const account = raw.slice("external:".length).trim();
    return account ? `외부 보유(${account})` : "외부 보유";
  }
  if (/[가-힣]/.test(raw)) return raw;
  return POSITION_STATUS_LABELS[raw.toLowerCase()] || "기타 상태";
}

export function stageLabel(stage: number | undefined): string {
  const n = Number(stage ?? 0);
  if (!Number.isFinite(n)) return "익절 전";
  return STAGE_LABELS[n] || `${n}단계`;
}

export function quantParamLabel(key: string): string {
  return QUANT_PARAM_LABELS[key] || "설정값";
}

export function candidateLabel(id: string | undefined): string {
  const raw = String(id || "").trim();
  if (!raw) return "후보";
  const matched = /^ql_(\d{8})_(\d+)$/.exec(raw);
  if (matched) {
    const day = matched[1];
    return `후보 ${day.slice(0, 4)}-${day.slice(4, 6)}-${day.slice(6, 8)} ${Number(matched[2])}번`;
  }
  if (/[가-힣]/.test(raw)) return raw;
  const tail = /(\d+)\s*$/.exec(raw);
  if (tail) return `후보 ${Number(tail[1])}번`;
  return "후보";
}

export function deferPriorityLabel(value: string | undefined): string {
  const raw = String(value || "").trim();
  if (!raw) return "";
  if (/[가-힣]/.test(raw)) return raw;
  return DEFER_PRIORITY_LABELS[raw.toLowerCase()] || "기타";
}

export function deferReasonLabel(value: string | undefined): string {
  const raw = String(value || "").trim();
  if (!raw) return "";
  if (/[가-힣]/.test(raw)) return plainKorean(raw);
  return DEFER_REASON_LABELS[raw.toLowerCase()] || "기타";
}

export function plainKorean(text: string | undefined): string {
  const raw = String(text || "");
  if (!raw) return "";
  return raw
    .replaceAll("R:R", "손익비")
    .replaceAll("PnL%", "손익률")
    .replaceAll("PnL", "손익")
    .replaceAll("SCHEDULE", "일정")
    .replaceAll("VWAP", "거래량가중평균")
    .replaceAll("Quant Lab", "전략 검증")
    .replaceAll("퀀트 랩", "전략 검증")
    .replace(/\bOOS\b/g, "검증구간")
    .replace(/\bIS\b/g, "학습구간")
    .replace(/\bMDD\b/g, "최대낙폭")
    .replace(/\bEV\b/g, "기대수익")
    .replace(/\bfollowup\b/gi, "후속기록")
    .replace(/\bsync\b/gi, "동기화");
}

export function signalTagLabel(tag: string | undefined): string {
  const raw = String(tag || "").trim();
  if (!raw) return "-";
  if (SIGNAL_TAG_LABELS[raw]) return SIGNAL_TAG_LABELS[raw];
  if (raw.startsWith("PRE_EVENT")) return "이벤트 직전";
  if (/[가-힣]/.test(raw)) return raw;
  return "기타 신호";
}

export function warningLabel(text: string | undefined): string {
  const raw = String(text || "").trim();
  if (!raw) return "";
  if (raw in WARNING_LABELS) return WARNING_LABELS[raw];
  const parts = raw.split(";").map((part) => part.trim()).filter(Boolean);
  if (parts.length > 1) {
    return parts.map((part) => warningLabel(part)).filter(Boolean).join(" · ");
  }
  if (raw.startsWith("missing:")) return `파일 없음: ${raw.slice("missing:".length)}`;
  if (raw.startsWith("corrupt:")) return `파일 손상: ${raw.slice("corrupt:".length)}`;
  if (raw.startsWith("supabase:")) return "기록이 아직 없습니다";
  if (/[가-힣]/.test(raw)) return plainKorean(raw);
  if (/failed to fetch|networkerror|load failed/i.test(raw)) return "연결에 실패했습니다";
  return "기록을 불러오지 못했습니다";
}

export function commandErrorLabel(detail: string | undefined): string {
  const raw = String(detail || "").trim();
  if (!raw) return "명령 등록 실패";
  return warningLabel(raw) || "명령 등록 실패";
}
