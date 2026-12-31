import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import {
  fetchEvents,
  fetchEventsCursor,
  ifNoneMatchHits,
  snapshotEtag,
} from "@/lib/dashboard-data";

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  const sp = new URL(request.url).searchParams;
  const opts = {
    category: sp.get("category") || undefined,
    q: sp.get("q") || undefined,
    limit: Number(sp.get("limit") || "50"),
  };
  const cursor = await fetchEventsCursor(opts);
  const headers = new Headers({ "Cache-Control": "private, no-cache" });
  if (cursor) headers.set("ETag", snapshotEtag(cursor));
  if (ifNoneMatchHits(request.headers.get("if-none-match"), cursor)) {
    return new NextResponse(null, { status: 304, headers });
  }
  return NextResponse.json(await fetchEvents(opts), { headers });
}
