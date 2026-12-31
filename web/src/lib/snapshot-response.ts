import { NextResponse } from "next/server";
import {
  fetchSnapshotUpdatedAt,
  ifNoneMatchHits,
  snapshotEtag,
} from "@/lib/dashboard-data";

/** 스냅샷이 그대로면 본문 없이 304. JSON 형태는 기존 응답과 같다. */
export async function snapshotJsonResponse(
  request: Request,
  key: string,
  load: () => Promise<Record<string, unknown>>,
): Promise<NextResponse> {
  const updatedAt = await fetchSnapshotUpdatedAt(key);
  const headers = new Headers({ "Cache-Control": "private, no-cache" });
  if (updatedAt) headers.set("ETag", snapshotEtag(updatedAt));
  if (ifNoneMatchHits(request.headers.get("if-none-match"), updatedAt)) {
    return new NextResponse(null, { status: 304, headers });
  }
  return NextResponse.json(await load(), { headers });
}
