import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { getSupabaseAdmin } from "@/lib/supabase";
import { fetchSnapshotUpdatedAt, ifNoneMatchHits, snapshotEtag } from "@/lib/dashboard-data";

const COLUMNS = "key, payload, data_warning, as_of, updated_at";

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "로그인이 필요합니다" }, { status: 401 });
  }
  const updatedAt = await fetchSnapshotUpdatedAt("us_sectors");
  const headers = new Headers({ "Cache-Control": "private, no-cache" });
  if (updatedAt) headers.set("ETag", snapshotEtag(updatedAt));
  if (ifNoneMatchHits(request.headers.get("if-none-match"), updatedAt)) {
    return new NextResponse(null, { status: 304, headers });
  }
  const sb = getSupabaseAdmin();
  if (!sb) {
    return NextResponse.json(
      {
        sectors: [],
        summary: null,
        config_weights: [],
        how_to_use: [],
        mapping_loaded: false,
        data_warning: "저장소 연결 키가 없습니다",
      },
      { headers },
    );
  }
  const { data, error } = await sb
    .from("dashboard_snapshots")
    .select(COLUMNS)
    .eq("key", "us_sectors")
    .maybeSingle();
  if (error || !data) {
    return NextResponse.json(
      {
        sectors: [],
        summary: null,
        config_weights: [],
        how_to_use: [],
        mapping_loaded: false,
        data_warning: "미국 섹터 기록이 아직 없습니다",
      },
      { headers },
    );
  }
  const payload = data.payload && typeof data.payload === "object" ? data.payload : {};
  return NextResponse.json(
    {
      ...payload,
      data_warning: data.data_warning || (payload as { data_warning?: string }).data_warning || "",
      as_of: data.as_of || (payload as { as_of?: string }).as_of || "",
      updated_at: data.updated_at || "",
    },
    { headers },
  );
}
