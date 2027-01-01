import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { fetchPositions } from "@/lib/dashboard-data";
import { snapshotJsonResponse } from "@/lib/snapshot-response";

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "로그인이 필요합니다" }, { status: 401 });
  }
  return snapshotJsonResponse(request, "positions", fetchPositions);
}
