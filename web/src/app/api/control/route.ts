import { createHash } from "crypto";
import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { getSupabaseAdmin } from "@/lib/supabase";
import { CONTROL_COLUMNS, isControlCommand } from "@/lib/control-tower";

const CONTROL_FINGERPRINT = "id, status, executed_at, result_msg";

type ControlFingerprintRow = {
  id?: string;
  status?: string;
  executed_at?: string | null;
  result_msg?: string | null;
};

function controlFingerprint(rows: ControlFingerprintRow[]): ControlFingerprintRow[] {
  return rows.map((row) => ({
    id: row.id || "",
    status: row.status || "",
    executed_at: row.executed_at || "",
    result_msg: row.result_msg || "",
  }));
}

function controlEtag(commands: unknown, warning: string): string {
  const digest = createHash("sha256")
    .update(JSON.stringify({ commands, warning }))
    .digest("hex")
    .slice(0, 16);
  return `"${digest}"`;
}

function controlHeaders(etag: string): Headers {
  const headers = new Headers({ "Cache-Control": "private, no-cache", ETag: etag });
  return headers;
}

function controlNotModified(request: Request, etag: string): boolean {
  const header = request.headers.get("if-none-match") || "";
  return header
    .split(",")
    .map((part) => part.trim())
    .some((part) => part === etag);
}

export async function GET(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "로그인이 필요합니다" }, { status: 401 });
  }
  const sb = getSupabaseAdmin();
  if (!sb) {
    const warning = "저장소 연결 키가 없습니다";
    const etag = controlEtag([], warning);
    const headers = controlHeaders(etag);
    if (controlNotModified(request, etag)) return new NextResponse(null, { status: 304, headers });
    return NextResponse.json({ commands: [], data_warning: warning }, { headers });
  }
  if (request.headers.get("if-none-match")) {
    const probe = await sb
      .from("control_commands")
      .select(CONTROL_FINGERPRINT)
      .order("created_at", { ascending: false })
      .limit(20);
    if (!probe.error) {
      const etag = controlEtag(controlFingerprint((probe.data || []) as ControlFingerprintRow[]), "");
      const headers = controlHeaders(etag);
      if (controlNotModified(request, etag)) return new NextResponse(null, { status: 304, headers });
    }
  }
  const { data, error } = await sb
    .from("control_commands")
    .select(CONTROL_COLUMNS)
    .order("created_at", { ascending: false })
    .limit(20);
  if (error) {
    return NextResponse.json({ commands: [], data_warning: "제어 기록을 불러오지 못했습니다" }, { status: 503 });
  }
  const commands = (data || []) as ControlFingerprintRow[];
  const etag = controlEtag(controlFingerprint(commands), "");
  const headers = controlHeaders(etag);
  return NextResponse.json({ commands: data || [] }, { headers });
}

export async function POST(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "로그인이 필요합니다" }, { status: 401 });
  }
  let body: { command_type?: unknown; payload?: unknown } = {};
  try {
    body = (await request.json()) as { command_type?: unknown; payload?: unknown };
  } catch {
    return NextResponse.json({ detail: "요청 형식이 올바르지 않습니다" }, { status: 400 });
  }
  if (!isControlCommand(body.command_type)) {
    return NextResponse.json({ detail: "허용되지 않은 명령입니다" }, { status: 400 });
  }
  const payload =
    body.payload && typeof body.payload === "object" && !Array.isArray(body.payload)
      ? (body.payload as Record<string, unknown>)
      : {};
  if (body.command_type === "PROMOTE_WEIGHT_CANDIDATE") {
    const candidateId = String(payload.candidate_id || "").trim();
    if (!candidateId || candidateId.length > 64) {
      return NextResponse.json({ detail: "후보를 지정해 주세요" }, { status: 400 });
    }
  }
  const sb = getSupabaseAdmin();
  if (!sb) {
    return NextResponse.json({ detail: "저장소 연결 키가 없습니다" }, { status: 503 });
  }
  const since = new Date(Date.now() - 60_000).toISOString();
  const candidateId = String(payload.candidate_id || "").trim();
  const promote = body.command_type === "PROMOTE_WEIGHT_CANDIDATE";
  const dup = await sb
    .from("control_commands")
    .select(promote ? "id, payload" : "id")
    .eq("command_type", body.command_type)
    .eq("status", "PENDING")
    .gte("created_at", since)
    .limit(promote ? 20 : 1);
  const pendingRows = (!dup.error && Array.isArray(dup.data) ? dup.data : []) as Array<{
    id?: string;
    payload?: { candidate_id?: unknown } | null;
  }>;
  if (pendingRows.length > 0) {
    const blocked =
      !promote ||
      pendingRows.some((row) => String(row.payload?.candidate_id || "").trim() === candidateId);
    if (blocked) {
      return NextResponse.json({ detail: "같은 명령이 이미 대기 중입니다." }, { status: 409 });
    }
  }
  const expires = new Date(Date.now() + 5 * 60_000).toISOString();
  const inserted = await sb
    .from("control_commands")
    .insert({
      command_type: body.command_type,
      payload:
        body.command_type === "PROMOTE_WEIGHT_CANDIDATE"
          ? { candidate_id: String(payload.candidate_id || "").trim() }
          : {},
      status: "PENDING",
      requested_by: "web_admin",
      expires_at: expires,
    })
    .select(CONTROL_COLUMNS)
    .maybeSingle();
  if (inserted.error || !inserted.data) {
    return NextResponse.json({ detail: "명령 등록 실패" }, { status: 503 });
  }
  return NextResponse.json({ command: inserted.data }, { status: 201 });
}
