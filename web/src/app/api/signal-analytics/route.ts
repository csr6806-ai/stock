import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { getSupabaseAdmin } from "@/lib/supabase";
import { fetchSnapshotUpdatedAt, ifNoneMatchHits, snapshotEtag } from "@/lib/dashboard-data";

const COLUMNS = "key, payload, data_warning, as_of, updated_at";

const EMPTY_TAGS = [
  { tag: "EVENT_TAILWIND_BUY", type: "OFFENSE", count: 0 },
  { tag: "US_LAG_CATCHUP", type: "OFFENSE", count: 0 },
  { tag: "KR_LEADER_DECOUPLING", type: "OFFENSE", count: 0 },
  { tag: "SUPER_RISK_ON", type: "OFFENSE", count: 0 },
  { tag: "US_GAP_OVEREXTENDED", type: "DEFENSE", count: 0 },
  { tag: "PRE_EVENT_*", type: "DEFENSE", count: 0 },
  { tag: "RISK_OFF", type: "DEFENSE", count: 0 },
];

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  const updatedAt = await fetchSnapshotUpdatedAt("signal_tags");
  const headers = new Headers({ "Cache-Control": "private, no-cache" });
  if (updatedAt) headers.set("ETag", snapshotEtag(updatedAt));
  if (ifNoneMatchHits(request.headers.get("if-none-match"), updatedAt)) {
    return new NextResponse(null, { status: 304, headers });
  }
  const sb = getSupabaseAdmin();
  if (!sb) {
    return NextResponse.json(
      { tags: EMPTY_TAGS, data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" },
      { headers },
    );
  }
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select(COLUMNS)
    .eq("key", "signal_tags")
    .maybeSingle();
  if (error || !data) {
    return NextResponse.json(
      { tags: EMPTY_TAGS, data_warning: "supabase:signal_tags 스냅샷 없음" },
      { headers },
    );
  }
  const payload = data.payload && typeof data.payload === "object" ? (data.payload as { tags?: unknown; data_warning?: string; as_of?: string }) : {};
  const tags = Array.isArray(payload.tags) && payload.tags.length ? payload.tags : EMPTY_TAGS;
  return NextResponse.json(
    {
      ...payload,
      tags,
      data_warning: data.data_warning || payload.data_warning || "",
      as_of: data.as_of || (payload as { as_of?: string }).as_of || "",
      updated_at: data.updated_at || "",
    },
    { headers },
  );
}
