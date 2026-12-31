-- =========================================================
-- ai-stock 대시보드 · Supabase 스키마
-- apple-shop 과 별도 프로젝트에서 실행하세요.
-- Supabase 대시보드 → SQL Editor → Run
-- 이후 grants.sql 실행
-- =========================================================

-- 선택: Auth 연동 프로필 (현재는 ADMIN_PASSWORD 게이트 위주)
create table if not exists public.profiles (
  id uuid primary key references auth.users(id) on delete cascade,
  email text,
  display_name text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- overview / positions / analytics 는 FastAPI JSON 계약을 그대로 jsonb 로 보관
create table if not exists public.dashboard_snapshots (
  key text primary key,              -- overview | positions | analytics
  payload jsonb not null default '{}'::jsonb,
  data_warning text not null default '',
  as_of timestamptz,
  updated_at timestamptz not null default now()
);

create index if not exists dashboard_snapshots_updated_at_idx
  on public.dashboard_snapshots (updated_at desc);

-- 관심종목
create table if not exists public.watchlist_items (
  id uuid primary key default gen_random_uuid(),
  code text not null,
  name text not null default '',
  note text not null default '',
  sort_order integer not null default 0,
  created_at timestamptz not null default now(),
  unique (code)
);

create index if not exists watchlist_items_sort_idx
  on public.watchlist_items (sort_order asc, created_at desc);

-- 포지션 행 (스냅샷 jsonb 와 병행 — 조회·필터용)
create table if not exists public.positions (
  id uuid primary key default gen_random_uuid(),
  source text not null default '',
  code text not null default '',
  name text not null default '',
  qty integer not null default 0,
  status text not null default '',
  entry_price numeric,
  last_price numeric,
  pnl_pct numeric,
  hard_stop numeric,
  stop_price numeric,
  tp1 numeric,
  tp2 numeric,
  stage integer not null default 0,
  holding_days integer,
  registered_at text,
  meta jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);

create index if not exists positions_source_idx on public.positions (source);
create index if not exists positions_code_idx on public.positions (code);
create index if not exists positions_updated_at_idx on public.positions (updated_at desc);

-- 체결·주문 로그 (워커가 append)
create table if not exists public.trades (
  id uuid primary key default gen_random_uuid(),
  code text not null default '',
  name text not null default '',
  side text not null default '' check (side in ('BUY', 'SELL', 'STOP', 'OTHER', '')),
  qty integer not null default 0,
  price numeric,
  pnl numeric,
  ts timestamptz not null default now(),
  meta jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists trades_ts_idx on public.trades (ts desc);
create index if not exists trades_side_idx on public.trades (side);
create index if not exists trades_code_idx on public.trades (code);

-- 시장·랭킹 스냅샷 (선택)
create table if not exists public.market_snapshots (
  id uuid primary key default gen_random_uuid(),
  kind text not null default 'rank',
  as_of timestamptz not null default now(),
  payload jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists market_snapshots_kind_as_of_idx
  on public.market_snapshots (kind, as_of desc);

-- 대시보드 이벤트 피드 (기존 logs/dashboard_events.jsonl 대응)
create table if not exists public.dashboard_events (
  id uuid primary key default gen_random_uuid(),
  ts timestamptz not null default now(),
  category text not null default '',
  title text not null default '',
  body text not null default '',
  meta jsonb not null default '{}'::jsonb,
  event_key text,
  created_at timestamptz not null default now()
);

-- 기존 운영 DB 마이그레이션 (create table if not exists 는 컬럼을 추가하지 않음)
alter table public.dashboard_events add column if not exists event_key text;

create index if not exists dashboard_events_ts_idx
  on public.dashboard_events (ts desc);
create index if not exists dashboard_events_category_idx
  on public.dashboard_events (category);
-- title 검색은 ilike 라 btree/GIN 인덱스를 추가하지 않는다.
-- event_key 유니크 제약이 있어야 PostgREST on_conflict=event_key 가 동작한다.
-- null 은 여러 행에 허용된다.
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

-- RLS: 기본 거부. 공개 anon 읽기 없음.
-- Next API · Python 워커는 service_role 로만 읽고 쓴다.
alter table public.profiles enable row level security;
alter table public.dashboard_snapshots enable row level security;
alter table public.watchlist_items enable row level security;
alter table public.positions enable row level security;
alter table public.trades enable row level security;
alter table public.market_snapshots enable row level security;
alter table public.dashboard_events enable row level security;

-- 웹 제어 명령 큐. 브라우저는 직접 쓰지 않고 Next API 가 service_role 로만 insert 한다.
create table if not exists public.control_commands (
  id uuid primary key default gen_random_uuid(),
  command_type text not null check (command_type in (
    'PAUSE_AUTO_BUY',
    'RESUME_AUTO_BUY',
    'EMERGENCY_STOP',
    'RUN_PICK',
    'RUN_MORNING',
    'SYNC_NOW',
    'RUN_QUANT_LAB',
    'PROMOTE_WEIGHT_CANDIDATE',
    'ROLLBACK_WEIGHTS'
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

-- 90일 지난 trades 를 지우기 전 일별 합계. 상세 행은 로컬 로그에 남긴다.
create table if not exists public.trade_daily_summaries (
  trade_day date primary key,
  buy_count integer not null default 0,
  sell_count integer not null default 0,
  other_count integer not null default 0,
  pnl numeric not null default 0,
  updated_at timestamptz not null default now()
);
alter table public.trade_daily_summaries enable row level security;

-- 테이블 권한 (service_role 은 기본 보유, anon/authenticated 는 grants.sql 참고)
grant usage on schema public to anon, authenticated, service_role;
grant all on all tables in schema public to service_role;
grant usage, select on all sequences in schema public to service_role;
