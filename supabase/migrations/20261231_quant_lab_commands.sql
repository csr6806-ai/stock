-- =========================================================
-- 20261231 · Quant Lab 원격 명령 허용
-- Supabase SQL Editor 에서 한 번 실행. 여러 번 실행해도 안전하다.
-- control_commands.command_type 허용 목록만 넓힌다.
-- =========================================================

alter table public.control_commands
  drop constraint if exists control_commands_command_type_check;

alter table public.control_commands
  add constraint control_commands_command_type_check
  check (command_type in (
    'PAUSE_AUTO_BUY',
    'RESUME_AUTO_BUY',
    'EMERGENCY_STOP',
    'RUN_PICK',
    'RUN_MORNING',
    'SYNC_NOW',
    'RUN_QUANT_LAB',
    'PROMOTE_WEIGHT_CANDIDATE',
    'ROLLBACK_WEIGHTS'
  ));
