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

/** 복기 탭 허용 일수 (1|3|7). */
export function normalizeReviewDays(days: number): 1 | 3 | 7 {
  if (days <= 1) return 1;
  if (days <= 3) return 3;
  return 7;
}

function recordWithinDays(row: Json, days: number, now = Date.now()): boolean {
  const raw = String(row.at || row.date || "");
  if (!raw) return true;
  const ts = Date.parse(raw.length <= 10 ? `${raw}T23:59:59` : raw);
  if (!Number.isFinite(ts)) return true;
  const cutoff = now - days * 24 * 60 * 60 * 1000;
  return ts >= cutoff;
}

function filterSideByDays(side: Json | undefined, days: number): Json {
  const base = side && typeof side === "object" ? { ...side } : { total: 0, records: [] };
  const records = Array.isArray(base.records)
    ? (base.records as Json[]).filter((r) => recordWithinDays(r, days))
    : [];
  return { ...base, records, total: records.length };
}

/** 스냅샷에 windows가 없을 때 7일 payload에서 일수로 잘라 반환. */
export function selectReviewWindow(payload: Json, days: number): Json {
  const safe = normalizeReviewDays(days);
  const windows = payload.windows;
  if (windows && typeof windows === "object" && !Array.isArray(windows)) {
    const selected = (windows as Record<string, Json>)[String(safe)];
    if (selected && typeof selected === "object") {
      const { windows: _w, ...rest } = selected;
      return { ...rest, days: safe };
    }
  }
  const { windows: _drop, ...rest } = payload;
  if ((payload.days as number) === safe) {
    return { ...rest, days: safe };
  }
  return {
    ...rest,
    days: safe,
    buy: filterSideByDays(payload.buy as Json | undefined, safe),
    sell: filterSideByDays(payload.sell as Json | undefined, safe),
    deferred: filterSideByDays(payload.deferred as Json | undefined, safe),
  };
}

const SNAPSHOT_COLUMNS = "payload, data_warning, as_of, updated_at";

function asRecord(value: unknown): Json {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Json) : {};
}

/** 이미 저장된 큰 스냅샷에서도 개요 화면 필드만 남긴다. */
export function projectOverview(payload: Json): Json {
  const bot = asRecord(payload.bot);
  const memory = asRecord(payload.memory);
  return {
    bot: { active: bot.active || "unknown" },
    memory: {
      mem_available_mb: memory.mem_available_mb,
      mem_total_mb: memory.mem_total_mb,
    },
    active_stop_count: payload.active_stop_count ?? 0,
    buys_today: payload.buys_today ?? 0,
    sells_today: payload.sells_today ?? 0,
    guard_blocks_today: payload.guard_blocks_today ?? 0,
    latest_briefing: payload.latest_briefing || "",
    as_of: payload.as_of || "",
    data_warning: payload.data_warning || "",
  };
}

/** 포지션 표와 CSV가 쓰는 필드만 남긴다. */
export function projectPositions(payload: Json): Json {
  const rows = Array.isArray(payload.positions) ? (payload.positions as Json[]) : [];
  return {
    positions: rows.map((row) => ({
      name: row?.name,
      pnl_pct: row?.pnl_pct,
      stage: row?.stage,
      status: row?.status,
    })),
    data_warning: payload.data_warning || "",
    as_of: payload.as_of || "",
  };
}

/** 분석 화면이 그리는 필드만 남긴다. */
export function projectAnalytics(payload: Json, days: number): Json {
  const rows = Array.isArray(payload.daily_pnl) ? (payload.daily_pnl as Json[]) : [];
  const reasons = Array.isArray(payload.guard_reasons) ? (payload.guard_reasons as Json[]) : [];
  return {
    days,
    n_trips: payload.n_trips ?? 0,
    win_rate: payload.win_rate ?? null,
    total_pnl: payload.total_pnl ?? null,
    daily_pnl: rows.slice(-days),
    guard_reasons: reasons.slice(0, 10).map((row) => ({
      reason: row?.reason,
      count: row?.count,
    })),
    data_warning: payload.data_warning || "",
    as_of: payload.as_of || "",
  };
}

/** 복기 화면이 그리는 필드만 남긴다. */
export function projectReview(payload: Json, days: number): Json {
  return {
    days,
    buy: asRecord(payload.buy),
    sell: asRecord(payload.sell),
    deferred: asRecord(payload.deferred),
    summary_lines: Array.isArray(payload.summary_lines) ? payload.summary_lines : [],
    data_warning: payload.data_warning || "",
    as_of: payload.as_of || "",
  };
}

export function clampEventLimit(raw: number | undefined): number {
  const n = Number(raw);
  if (!Number.isFinite(n) || n <= 0) return 50;
  return Math.min(Math.floor(n), 200);
}

export function snapshotEtag(updatedAt: string): string {
  return `"${updatedAt}"`;
}

const PULSE_KEYS = [
  "overview",
  "positions",
  "analytics",
  "review",
  "us_sectors",
  "signal_tags",
  "quant_lab",
] as const;

/** 스냅샷 updated_at 을 한 번에 읽어 폴링 요청 수를 줄인다. */
export async function fetchPulse(opts: { category?: string; q?: string }): Promise<Record<string, string>> {
  const sb = getSupabaseAdmin();
  const out: Record<string, string> = {
    overview: "",
    positions: "",
    analytics: "",
    review: "",
    us_sectors: "",
    signal_tags: "",
    quant_lab: "",
    events: "",
  };
  if (!sb) return out;
  const [snapshotResult, events] = await Promise.all([
    sb.from("dashboard_snapshots").select("key, updated_at").in("key", [...PULSE_KEYS]),
    fetchEventsCursor(opts),
  ]);
  const { data, error } = snapshotResult;
  if (!error && Array.isArray(data)) {
    for (const row of data) {
      const key = String(row.key || "");
      if (key in out && row.updated_at) out[key] = String(row.updated_at);
    }
  }
  out.events = events;
  return out;
}

export function pulseToken(pulse: Record<string, string>): string {
  return [
    "overview",
    "positions",
    "analytics",
    "review",
    "us_sectors",
    "signal_tags",
    "quant_lab",
    "events",
  ]
    .map((key) => `${key}:${pulse[key] || ""}`)
    .join("|");
}

/** 본문 없이 updated_at 만 읽어 폴링 Egress 를 줄인다. */
export async function fetchSnapshotUpdatedAt(key: string): Promise<string> {
  const sb = getSupabaseAdmin();
  if (!sb) return "";
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select("updated_at")
    .eq("key", key)
    .maybeSingle();
  if (error || !data?.updated_at) return "";
  return String(data.updated_at);
}

export function ifNoneMatchHits(header: string | null, updatedAt: string): boolean {
  if (!header || !updatedAt) return false;
  const want = snapshotEtag(updatedAt);
  return header
    .split(",")
    .map((part) => part.trim())
    .some((part) => part === want || part === updatedAt);
}

const OVERVIEW_PATHS =
  "data_warning, as_of, bot:payload->bot, memory:payload->memory, active_stop_count:payload->active_stop_count, buys_today:payload->buys_today, sells_today:payload->sells_today, guard_blocks_today:payload->guard_blocks_today, latest_briefing:payload->latest_briefing, payload_as_of:payload->as_of, payload_warning:payload->data_warning";

export async function fetchOverview(): Promise<Json> {
  const sb = getSupabaseAdmin();
  if (!sb) return { ...emptyOverview(), data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" };
  const lean = await sb.from("dashboard_snapshots").select(OVERVIEW_PATHS).eq("key", "overview").maybeSingle();
  const leanRow = lean.data as Json | null;
  if (!lean.error && leanRow && leanRow.bot) {
    return projectOverview({
      bot: leanRow.bot,
      memory: leanRow.memory,
      active_stop_count: leanRow.active_stop_count,
      buys_today: leanRow.buys_today,
      sells_today: leanRow.sells_today,
      guard_blocks_today: leanRow.guard_blocks_today,
      latest_briefing: leanRow.latest_briefing,
      data_warning: leanRow.data_warning || leanRow.payload_warning || "",
      as_of: leanRow.as_of || leanRow.payload_as_of || "",
    });
  }
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select(SNAPSHOT_COLUMNS)
    .eq("key", "overview")
    .maybeSingle();
  if (error || !data?.payload) {
    return {
      ...emptyOverview(),
      data_warning: error?.message || lean.error?.message || "overview 스냅샷 없음",
    };
  }
  const payload = data.payload as Json;
  return projectOverview({
    ...payload,
    data_warning: data.data_warning || payload.data_warning || "",
    as_of: data.as_of || payload.as_of,
  });
}

export async function fetchPositions(): Promise<Json> {
  const sb = getSupabaseAdmin();
  if (!sb) return { ...emptyPositions(), data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" };
  const lean = await sb
    .from("dashboard_snapshots")
    .select("data_warning, as_of, positions:payload->positions, payload_as_of:payload->as_of, payload_warning:payload->data_warning")
    .eq("key", "positions")
    .maybeSingle();
  const leanRow = lean.data as Json | null;
  if (!lean.error && leanRow && Array.isArray(leanRow.positions)) {
    return projectPositions({
      positions: leanRow.positions,
      data_warning: leanRow.data_warning || leanRow.payload_warning || "",
      as_of: leanRow.as_of || leanRow.payload_as_of || "",
    });
  }
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select(SNAPSHOT_COLUMNS)
    .eq("key", "positions")
    .maybeSingle();
  if (error || !data?.payload) {
    return {
      ...emptyPositions(),
      data_warning: error?.message || lean.error?.message || "positions 스냅샷 없음",
    };
  }
  const payload = data.payload as Json;
  return projectPositions({
    ...payload,
    data_warning: data.data_warning || payload.data_warning || "",
    as_of: data.as_of || payload.as_of,
  });
}

function normalizeAnalyticsDays(days: number): 7 | 14 | 30 {
  if (days <= 7) return 7;
  if (days <= 14) return 14;
  return 30;
}

export async function fetchAnalytics(days = 30): Promise<Json> {
  const safeDays = normalizeAnalyticsDays(Number.isFinite(days) ? days : 30);
  const sb = getSupabaseAdmin();
  if (!sb) return { ...emptyAnalytics(safeDays), data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" };
  const lean = await sb
    .from("dashboard_snapshots")
    .select(
      "data_warning, as_of, n_trips:payload->n_trips, win_rate:payload->win_rate, total_pnl:payload->total_pnl, daily_pnl:payload->daily_pnl, guard_reasons:payload->guard_reasons, payload_as_of:payload->as_of, payload_warning:payload->data_warning",
    )
    .eq("key", "analytics")
    .maybeSingle();
  const leanRow = lean.data as Json | null;
  if (!lean.error && leanRow && (Array.isArray(leanRow.daily_pnl) || leanRow.n_trips != null)) {
    return projectAnalytics(
      {
        n_trips: leanRow.n_trips,
        win_rate: leanRow.win_rate,
        total_pnl: leanRow.total_pnl,
        daily_pnl: leanRow.daily_pnl,
        guard_reasons: leanRow.guard_reasons,
        data_warning: leanRow.data_warning || leanRow.payload_warning || "",
        as_of: leanRow.as_of || leanRow.payload_as_of || "",
      },
      safeDays,
    );
  }
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select(SNAPSHOT_COLUMNS)
    .eq("key", "analytics")
    .maybeSingle();
  if (error || !data?.payload) {
    return {
      ...emptyAnalytics(safeDays),
      data_warning: error?.message || lean.error?.message || "analytics 스냅샷 없음",
    };
  }
  const payload = data.payload as Json;
  return projectAnalytics(
    {
      ...payload,
      data_warning: data.data_warning || payload.data_warning || "",
      as_of: data.as_of || payload.as_of,
    },
    safeDays,
  );
}

export async function fetchReview(days = 7): Promise<Json> {
  const safeDays = normalizeReviewDays(Number.isFinite(days) ? days : 7);
  const sb = getSupabaseAdmin();
  if (!sb) {
    return { ...emptyReview(safeDays), data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" };
  }
  const windowPath = `payload->windows->${safeDays}`;
  const pathSelect =
    `data_warning, as_of, updated_at, buy:${windowPath}->buy, sell:${windowPath}->sell, ` +
    `deferred:${windowPath}->deferred, summary_lines:${windowPath}->summary_lines, ` +
    `window_days:${windowPath}->days, window_warning:${windowPath}->data_warning, window_as_of:${windowPath}->as_of`;
  const pathed = await sb
    .from("dashboard_snapshots")
    .select(pathSelect)
    .eq("key", "review")
    .maybeSingle();
  const pathRow = pathed.data as Json | null;
  if (
    !pathed.error &&
    pathRow &&
    (asRecord(pathRow.buy).records || asRecord(pathRow.sell).records || Array.isArray(pathRow.summary_lines))
  ) {
    return projectReview(
      {
        days: pathRow.window_days ?? safeDays,
        buy: pathRow.buy,
        sell: pathRow.sell,
        deferred: pathRow.deferred,
        summary_lines: pathRow.summary_lines,
        data_warning: String(pathRow.data_warning || pathRow.window_warning || ""),
        as_of: pathRow.as_of || pathRow.window_as_of || "",
      },
      safeDays,
    );
  }
  const windowSelect = `data_warning, as_of, updated_at, review_window:payload->windows->${safeDays}`;
  const windowed = await sb
    .from("dashboard_snapshots")
    .select(windowSelect)
    .eq("key", "review")
    .maybeSingle();
  const windowRow = windowed.data as Json | null;
  const reviewWindow = windowRow?.review_window;
  if (
    !windowed.error &&
    reviewWindow &&
    typeof reviewWindow === "object" &&
    !Array.isArray(reviewWindow)
  ) {
    const selected = reviewWindow as Json;
    const { windows: _drop, ...rest } = selected;
    return projectReview(
      {
        ...rest,
        data_warning: String(windowRow?.data_warning || rest.data_warning || ""),
        as_of: windowRow?.as_of || rest.as_of,
      },
      safeDays,
    );
  }
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select(SNAPSHOT_COLUMNS)
    .eq("key", "review")
    .maybeSingle();
  if (error || !data?.payload) {
    return {
      ...emptyReview(safeDays),
      data_warning:
        error?.message ||
        windowed.error?.message ||
        pathed.error?.message ||
        "review 스냅샷 없음 — 워커 sync 필요",
    };
  }
  const payload = data.payload as Json;
  const selected = selectReviewWindow(payload, safeDays);
  return projectReview(
    {
      ...selected,
      data_warning: data.data_warning || selected.data_warning || payload.data_warning || "",
      as_of: data.as_of || selected.as_of || payload.as_of,
    },
    safeDays,
  );
}

/** 목록 본문 없이 최신 이벤트 id·시각만 읽어 폴링 Egress 를 줄인다. */
export async function fetchEventsCursor(opts: {
  category?: string;
  q?: string;
}): Promise<string> {
  const sb = getSupabaseAdmin();
  if (!sb) return "";
  let query = sb
    .from("dashboard_events")
    .select("id, ts")
    .order("ts", { ascending: false })
    .limit(1);
  if (opts.category) {
    query = query.eq("category", opts.category);
  }
  if (opts.q) {
    query = query.or(`title.ilike.%${opts.q}%,body.ilike.%${opts.q}%`);
  }
  const { data, error } = await query;
  const row = !error && Array.isArray(data) ? data[0] : null;
  if (!row?.id || !row?.ts) return "";
  return `${row.id}|${row.ts}`;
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
  const limit = clampEventLimit(opts.limit);
  let query = sb
    .from("dashboard_events")
    .select("id, ts, category, title, body")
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
    body: String(row.body || "").slice(0, 800),
  }));
  return { events, data_warning: events.length ? "" : "empty" };
}
