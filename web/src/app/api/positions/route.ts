import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { fetchPositions } from "@/lib/dashboard-data";

export async function GET() {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  return NextResponse.json(await fetchPositions());
}
