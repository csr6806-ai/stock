-- =========================================================
-- ai-stock · 권한/RLS 정책 (schema.sql 실행 후)
-- SQL Editor에 붙여넣고 Run
-- =========================================================

grant usage on schema public to anon, authenticated, service_role;

-- 민감 테이블: anon/authenticated 에게는 SELECT/INSERT 부여하지 않음
-- (대시보드 Next API · 워커는 SUPABASE_SERVICE_ROLE_KEY 사용)

revoke all on table public.dashboard_snapshots from anon, authenticated;
revoke all on table public.positions from anon, authenticated;
revoke all on table public.trades from anon, authenticated;
revoke all on table public.dashboard_events from anon, authenticated;
revoke all on table public.market_snapshots from anon, authenticated;
revoke all on table public.watchlist_items from anon, authenticated;
revoke all on table public.profiles from anon, authenticated;
revoke all on table public.trade_daily_summaries from anon, authenticated;
revoke all on table public.control_commands from anon, authenticated;

grant all on table public.dashboard_snapshots to service_role;
grant all on table public.positions to service_role;
grant all on table public.trades to service_role;
grant all on table public.dashboard_events to service_role;
grant all on table public.market_snapshots to service_role;
grant all on table public.watchlist_items to service_role;
grant select, insert, update on table public.profiles to service_role;
grant all on table public.trade_daily_summaries to service_role;
grant all on table public.control_commands to service_role;
grant usage, select on all sequences in schema public to service_role;

-- profiles: 본인만 (향후 Auth 사용 시)
drop policy if exists "profiles_select_own" on public.profiles;
drop policy if exists "profiles_insert_own" on public.profiles;
drop policy if exists "profiles_update_own" on public.profiles;

create policy "profiles_select_own"
  on public.profiles for select
  to authenticated
  using (auth.uid() = id);

create policy "profiles_insert_own"
  on public.profiles for insert
  to authenticated
  with check (auth.uid() = id);

create policy "profiles_update_own"
  on public.profiles for update
  to authenticated
  using (auth.uid() = id)
  with check (auth.uid() = id);

grant select, insert, update on table public.profiles to authenticated;
