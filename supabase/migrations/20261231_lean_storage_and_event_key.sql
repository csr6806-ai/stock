-- =========================================================
-- 20261231 · 저장량·Egress 최소화 + event_key 유니크 제약
-- Supabase SQL Editor 에서 실행. 여러 번 실행해도 안전하다.
-- RLS 는 끄지 않고, anon/authenticated 권한도 추가하지 않는다.
-- =========================================================

-- event_key 가 비어 있는 옛 행은 중복 제거 대상에서 제외한다.
-- 같은 event_key 가 여러 개면 가장 먼저 생긴 행만 남긴다.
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

-- 빈 문자열은 유니크 충돌을 일으키므로 null 로 둔다.
update public.dashboard_events
set event_key = null
where event_key is not null
  and btrim(event_key) = '';

-- 부분 유니크 인덱스(where event_key is not null)는
-- PostgREST on_conflict=event_key 대상으로 쓰이지 않는다.
drop index if exists public.dashboard_events_event_key_uidx;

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

-- title ilike 검색은 btree 를 쓰지 않는다. 전문검색을 쓰지 않으므로
-- pg_trgm GIN 인덱스는 추가하지 않고, 쓰이지 않는 btree 만 제거한다.
drop index if exists public.dashboard_events_title_trgm_idx;

-- 90일 지난 체결을 지우기 전 일별 합계를 남긴다.
create table if not exists public.trade_daily_summaries (
  trade_day date primary key,
  buy_count integer not null default 0,
  sell_count integer not null default 0,
  other_count integer not null default 0,
  pnl numeric not null default 0,
  updated_at timestamptz not null default now()
);

alter table public.trade_daily_summaries enable row level security;
revoke all on table public.trade_daily_summaries from anon, authenticated;
grant all on table public.trade_daily_summaries to service_role;

create or replace function public.prune_old_records()
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  events_deleted integer := 0;
  markets_deleted integer := 0;
  trades_deleted integer := 0;
  summary_days integer := 0;
begin
  delete from public.dashboard_events
  where coalesce(ts, created_at) < now() - interval '30 days';
  get diagnostics events_deleted = row_count;

  delete from public.market_snapshots
  where coalesce(as_of, created_at) < now() - interval '14 days';
  get diagnostics markets_deleted = row_count;

  with doomed as (
    delete from public.trades
    where ts < now() - interval '90 days'
    returning side, pnl, ts
  ),
  summarized as (
    insert into public.trade_daily_summaries as s (
      trade_day, buy_count, sell_count, other_count, pnl, updated_at
    )
    select
      (timezone('Asia/Seoul', d.ts))::date,
      count(*) filter (where d.side = 'BUY')::integer,
      count(*) filter (where d.side = 'SELL')::integer,
      count(*) filter (where d.side not in ('BUY', 'SELL'))::integer,
      coalesce(sum(d.pnl), 0),
      now()
    from doomed d
    group by 1
    on conflict (trade_day) do update
      set buy_count = s.buy_count + excluded.buy_count,
          sell_count = s.sell_count + excluded.sell_count,
          other_count = s.other_count + excluded.other_count,
          pnl = s.pnl + excluded.pnl,
          updated_at = now()
    returning 1
  )
  select
    (select count(*) from summarized),
    (select count(*) from doomed)
  into summary_days, trades_deleted;

  return jsonb_build_object(
    'events_deleted', events_deleted,
    'market_snapshots_deleted', markets_deleted,
    'trade_days_summarized', summary_days,
    'trades_deleted', trades_deleted
  );
end;
$$;

revoke all on function public.prune_old_records() from public, anon, authenticated;
grant execute on function public.prune_old_records() to service_role;

-- pg_cron 이 켜져 있을 때만 매일 03:15 KST(18:15 UTC)에 정리한다.
-- 확장이 없으면 이 블록은 건너뛰고, 필요할 때
--   select public.prune_old_records();
-- 를 직접 호출한다.
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    if not exists (
      select 1 from cron.job where jobname = 'prune-old-records'
    ) then
      perform cron.schedule(
        'prune-old-records',
        '15 18 * * *',
        'select public.prune_old_records()'
      );
    end if;
  end if;
exception
  when undefined_table or insufficient_privilege then
    raise notice 'pg_cron schedule skipped';
end $$;
