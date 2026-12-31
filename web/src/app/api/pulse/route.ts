import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { fetchPulse, ifNoneMatchHits, pulseToken, snapshotEtag } from "@/lib/dashboard-data";

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  const sp = new URL(request.url).searchParams;
  const pulse = await fetchPulse({
    category: sp.get("category") || undefined,
    q: sp.get("q") || undefined,
  });
  const token = pulseToken(pulse);
  const headers = new Headers({ "Cache-Control": "private, no-cache" });
  if (token) headers.set("ETag", snapshotEtag(token));
  if (ifNoneMatchHits(request.headers.get("if-none-match"), token)) {
    return new NextResponse(null, { status: 304, headers });
  }
  return NextResponse.json(pulse, { headers });
}
