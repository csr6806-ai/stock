import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { fetchEvents } from "@/lib/dashboard-data";

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  const sp = new URL(request.url).searchParams;
  const result = await fetchEvents({
    category: sp.get("category") || undefined,
    q: sp.get("q") || undefined,
    limit: Number(sp.get("limit") || "100"),
  });
  return NextResponse.json(result);
}
