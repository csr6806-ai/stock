import { getSupabaseAdmin } from "@/lib/supabase";

type Json = Record<string, unknown>;

function emptyOverview(): Json {
  return {
    bot: { unit: "ai-stock", active: "unknown" },
    dashboard_service: { unit: "ai-stock-dashboard", active: "unknown" },
    memory: {},
    active_stop_count: 0,
    gap_waiting: 0,
    last_heartbeat: "",
    as_of: new Date().toISOString(),
    data_warning: "supabase:overview 스냅샷 없음 — 워커 sync 필요",
    buys_today: 0,
    sells_today: 0,
    guard_blocks_today: 0,
    latest_briefing: "",
  };
}

function emptyPositions(): Json {
  return {
    positions: [],
    active_stop_count: 0,
    gap_waiting: 0,
    data_warning: "supabase:positions 스냅샷 없음",
    as_of: new Date().toISOString(),
  };
}

function emptyAnalytics(days: number): Json {
  return {
    days,
    n_trips: 0,
    win_rate: null,
    payoff: null,
    profit_factor: null,
    total_pnl: null,
    daily_pnl: [],
    guard_reasons: [],
    data_warning: "supabase:analytics 스냅샷 없음",
    as_of: new Date().toISOString(),
  };
}

function emptyReview(days: number): Json {
  return {
    days,
    buy: { total: 0, records: [] },
    sell: { total: 0, records: [] },
    deferred: { total: 0, records: [] },
    summary_lines: [],
    data_warning: "supabase:review 스냅샷 없음",
    as_of: new Date().toISOString(),
  };
}

export async function fetchOverview(): Promise<Json> {
  const sb = getSupabaseAdmin();
  if (!sb) return { ...emptyOverview(), data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" };
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select("payload, data_warning, as_of")
    .eq("key", "overview")
    .maybeSingle();
  if (error || !data?.payload) {
    return {
      ...emptyOverview(),
      data_warning: error?.message || "overview 스냅샷 없음",
    };
  }
  const payload = data.payload as Json;
  return {
    ...payload,
    data_warning: data.data_warning || payload.data_warning || "",
    as_of: data.as_of || payload.as_of,
  };
}

export async function fetchPositions(): Promise<Json> {
  const sb = getSupabaseAdmin();
  if (!sb) return { ...emptyPositions(), data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" };
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select("payload, data_warning, as_of")
    .eq("key", "positions")
    .maybeSingle();
  if (error || !data?.payload) {
    return {
      ...emptyPositions(),
      data_warning: error?.message || "positions 스냅샷 없음",
    };
  }
  const payload = data.payload as Json;
  return {
    ...payload,
    data_warning: data.data_warning || payload.data_warning || "",
    as_of: data.as_of || payload.as_of,
  };
}

export async function fetchAnalytics(days = 30): Promise<Json> {
  const sb = getSupabaseAdmin();
  if (!sb) return { ...emptyAnalytics(days), data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" };
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select("payload, data_warning, as_of")
    .eq("key", "analytics")
    .maybeSingle();
  if (error || !data?.payload) {
    return {
      ...emptyAnalytics(days),
      data_warning: error?.message || "analytics 스냅샷 없음",
    };
  }
  const payload = data.payload as Json;
  return {
    ...payload,
    days: payload.days ?? days,
    data_warning: data.data_warning || payload.data_warning || "",
    as_of: data.as_of || payload.as_of,
  };
}

export async function fetchReview(days = 7): Promise<Json> {
  const sb = getSupabaseAdmin();
  if (!sb) return { ...emptyReview(days), data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" };
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select("payload, data_warning, as_of")
    .eq("key", "review")
    .maybeSingle();
  if (error || !data?.payload) {
    return {
      ...emptyReview(days),
      data_warning: error?.message || "review 스냅샷 없음 — 워커 sync 필요",
    };
  }
  const payload = data.payload as Json;
  return {
    ...payload,
    days: payload.days ?? days,
    data_warning: data.data_warning || payload.data_warning || "",
    as_of: data.as_of || payload.as_of,
  };
}

export async function fetchEvents(opts: {
  category?: string;
  q?: string;
  limit?: number;
}): Promise<{ events: Json[]; data_warning: string }> {
  const sb = getSupabaseAdmin();
  if (!sb) {
    return { events: [], data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" };
  }
  const limit = Math.max(1, Math.min(opts.limit ?? 100, 500));
  let query = sb
    .from("dashboard_events")
    .select("id, ts, category, title, body, meta")
    .order("ts", { ascending: false })
    .limit(limit);
  if (opts.category) {
    query = query.eq("category", opts.category);
  }
  if (opts.q) {
    query = query.or(`title.ilike.%${opts.q}%,body.ilike.%${opts.q}%`);
  }
  const { data, error } = await query;
  if (error) {
    return { events: [], data_warning: error.message };
  }
  const events = (data || []).map((row) => ({
    id: row.id,
    ts: row.ts,
    category: row.category,
    title: row.title,
    body: row.body,
    ...(typeof row.meta === "object" && row.meta ? row.meta : {}),
  }));
  return { events, data_warning: events.length ? "" : "empty" };
}
