import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { fetchAnalytics } from "@/lib/dashboard-data";

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  const raw = Number(new URL(request.url).searchParams.get("days") || "30");
  const days = Number.isFinite(raw) ? raw : 30;
  return NextResponse.json(await fetchAnalytics(days));
}
