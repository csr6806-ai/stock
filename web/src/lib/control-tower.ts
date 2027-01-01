export const CONTROL_COMMANDS = [
  "PAUSE_AUTO_BUY",
  "RESUME_AUTO_BUY",
  "EMERGENCY_STOP",
  "RUN_PICK",
  "RUN_MORNING",
  "SYNC_NOW",
  "RUN_QUANT_LAB",
  "PROMOTE_WEIGHT_CANDIDATE",
  "ROLLBACK_WEIGHTS",
] as const;

export type ControlCommandType = (typeof CONTROL_COMMANDS)[number];

export function isControlCommand(value: unknown): value is ControlCommandType {
  return typeof value === "string" && (CONTROL_COMMANDS as readonly string[]).includes(value);
}

const COMMAND_LABELS: Record<ControlCommandType, string> = {
  PAUSE_AUTO_BUY: "자동매매 일시정지",
  RESUME_AUTO_BUY: "자동매매 재개",
  EMERGENCY_STOP: "긴급 정지",
  RUN_PICK: "익일 추천 실행",
  RUN_MORNING: "오전 추천 실행",
  SYNC_NOW: "즉시 동기화",
  RUN_QUANT_LAB: "전략 검증",
  PROMOTE_WEIGHT_CANDIDATE: "후보 승인 반영",
  ROLLBACK_WEIGHTS: "직전 설정 복구",
};

const STATUS_LABELS: Record<string, string> = {
  PENDING: "대기",
  RUNNING: "실행 중",
  DONE: "완료",
  FAILED: "실패",
  EXPIRED: "만료",
};

export function controlCommandLabel(value: string | undefined): string {
  if (value && value in COMMAND_LABELS) return COMMAND_LABELS[value as ControlCommandType];
  return "기타 명령";
}

export function controlStatusLabel(value: string | undefined): string {
  if (value && STATUS_LABELS[value]) return STATUS_LABELS[value];
  return value ? "기타 상태" : "-";
}

export function controlTimeLabel(value: string | undefined): string {
  const text = String(value || "").trim();
  if (!text) return "";
  const stamp = new Date(text);
  if (Number.isNaN(stamp.getTime())) return text;
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).formatToParts(stamp);
  const pick = (type: Intl.DateTimeFormatPartTypes) => parts.find((part) => part.type === type)?.value || "";
  return `${pick("year")}-${pick("month")}-${pick("day")} ${pick("hour")}:${pick("minute")}:${pick("second")}`;
}

export const CONTROL_COLUMNS =
  "id, command_type, status, result_msg, created_at, executed_at";
