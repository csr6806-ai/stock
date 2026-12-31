import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { fetchPositions } from "@/lib/dashboard-data";
import { snapshotJsonResponse } from "@/lib/snapshot-response";

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  return snapshotJsonResponse(request, "positions", fetchPositions);
}
