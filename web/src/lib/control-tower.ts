export const CONTROL_COMMANDS = [
  "PAUSE_AUTO_BUY",
  "RESUME_AUTO_BUY",
  "EMERGENCY_STOP",
  "RUN_PICK",
  "RUN_MORNING",
  "SYNC_NOW",
] as const;

export type ControlCommandType = (typeof CONTROL_COMMANDS)[number];

export function isControlCommand(value: unknown): value is ControlCommandType {
  return typeof value === "string" && (CONTROL_COMMANDS as readonly string[]).includes(value);
}

export const CONTROL_COLUMNS =
  "id, command_type, status, result_msg, created_at, executed_at";
