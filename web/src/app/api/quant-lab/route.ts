import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { getSupabaseAdmin } from "@/lib/supabase";
import { fetchSnapshotUpdatedAt, ifNoneMatchHits, snapshotEtag } from "@/lib/dashboard-data";

const COLUMNS = "key, payload, data_warning, as_of, updated_at";

const EMPTY = {
  sample_count: 0,
  drift: [],
  top_tags: [],
  bottom_tags: [],
  shadow: [],
  baseline: {},
  baseline_metrics: {},
};

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  const updatedAt = await fetchSnapshotUpdatedAt("quant_lab");
  const headers = new Headers({ "Cache-Control": "private, no-cache" });
  if (updatedAt) headers.set("ETag", snapshotEtag(updatedAt));
  if (ifNoneMatchHits(request.headers.get("if-none-match"), updatedAt)) {
    return new NextResponse(null, { status: 304, headers });
  }
  const sb = getSupabaseAdmin();
  if (!sb) {
    return NextResponse.json(
      { ...EMPTY, data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" },
      { headers },
    );
  }
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select(COLUMNS)
    .eq("key", "quant_lab")
    .maybeSingle();
  if (error || !data) {
    return NextResponse.json(
      { ...EMPTY, data_warning: "supabase:quant_lab 스냅샷 없음" },
      { headers },
    );
  }
  const payload = data.payload && typeof data.payload === "object" ? data.payload : {};
  return NextResponse.json(
    {
      ...EMPTY,
      ...payload,
      data_warning: data.data_warning || (payload as { data_warning?: string }).data_warning || "",
      as_of: data.as_of || (payload as { as_of?: string }).as_of || "",
      updated_at: data.updated_at || "",
    },
    { headers },
  );
}
