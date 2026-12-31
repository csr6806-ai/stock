-- =========================================================
-- 20261231 · Control Tower v2
-- Supabase SQL Editor 에서 한 번 실행. 여러 번 실행해도 안전하다.
-- RLS 는 끄지 않고, anon/authenticated 권한도 추가하지 않는다.
-- =========================================================

-- event_key 중복이 있으면 가장 먼저 생긴 행만 남긴다.
with ranked as (
  select
    id,
    row_number() over (
      partition by event_key
      order by created_at asc nulls last, id asc
    ) as rn
  from public.dashboard_events
  where event_key is not null
    and btrim(event_key) <> ''
)
delete from public.dashboard_events d
using ranked r
where d.id = r.id
  and r.rn > 1;

update public.dashboard_events
set event_key = null
where event_key is not null
  and btrim(event_key) = '';

do $$
begin
  if not exists (
    select 1
    from pg_constraint
    where conname = 'dashboard_events_event_key_key'
      and conrelid = 'public.dashboard_events'::regclass
  ) then
    alter table public.dashboard_events
      add constraint dashboard_events_event_key_key unique (event_key);
  end if;
end $$;

create table if not exists public.control_commands (
  id uuid primary key default gen_random_uuid(),
  command_type text not null check (command_type in (
    'PAUSE_AUTO_BUY',
    'RESUME_AUTO_BUY',
    'EMERGENCY_STOP',
    'RUN_PICK',
    'RUN_MORNING',
    'SYNC_NOW'
  )),
  payload jsonb not null default '{}'::jsonb,
  status text not null default 'PENDING' check (status in (
    'PENDING', 'RUNNING', 'DONE', 'FAILED', 'EXPIRED'
  )),
  requested_by text not null default 'web_admin',
  result_msg text not null default '',
  created_at timestamptz not null default now(),
  expires_at timestamptz not null default (now() + interval '5 minutes'),
  executed_at timestamptz
);

create index if not exists control_commands_poll_idx
  on public.control_commands (status, expires_at, created_at);

alter table public.control_commands enable row level security;
revoke all on table public.control_commands from anon, authenticated;
grant all on table public.control_commands to service_role;

create or replace function public.prune_control_tower_records()
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  commands_deleted integer := 0;
  events_deleted integer := 0;
begin
  delete from public.control_commands
  where created_at < now() - interval '7 days';
  get diagnostics commands_deleted = row_count;

  delete from public.dashboard_events
  where coalesce(ts, created_at) < now() - interval '30 days';
  get diagnostics events_deleted = row_count;

  return jsonb_build_object(
    'control_commands_deleted', commands_deleted,
    'dashboard_events_deleted', events_deleted
  );
end;
$$;

revoke all on function public.prune_control_tower_records() from public, anon, authenticated;
grant execute on function public.prune_control_tower_records() to service_role;

-- pg_cron 이 켜져 있을 때만 매일 03:20 KST(18:20 UTC)에 정리한다.
-- 확장이 없으면 이 블록은 건너뛰고, 필요할 때
--   select public.prune_control_tower_records();
-- 를 직접 호출한다.
-- do $$
-- begin
--   if exists (select 1 from pg_extension where extname = 'pg_cron') then
--     if not exists (
--       select 1 from cron.job where jobname = 'prune-control-tower-records'
--     ) then
--       perform cron.schedule(
--         'prune-control-tower-records',
--         '20 18 * * *',
--         'select public.prune_control_tower_records()'
--       );
--     end if;
--   end if;
-- exception
--   when undefined_table or insufficient_privilege then
--     raise notice 'pg_cron schedule skipped';
-- end $$;
