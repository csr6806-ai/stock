import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { fetchReview, normalizeReviewDays } from "@/lib/dashboard-data";
import { snapshotJsonResponse } from "@/lib/snapshot-response";

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  const raw = Number(new URL(request.url).searchParams.get("days") || "7");
  const days = normalizeReviewDays(Number.isFinite(raw) ? raw : 7);
  return snapshotJsonResponse(request, "review", () => fetchReview(days));
}
