import { NextResponse } from "next/server";
import { isAdminAuthenticated } from "@/lib/admin-session";
import { getSupabaseAdmin } from "@/lib/supabase";
import { CONTROL_COLUMNS, isControlCommand } from "@/lib/control-tower";

export async function GET() {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  const sb = getSupabaseAdmin();
  if (!sb) {
    return NextResponse.json({ commands: [], data_warning: "SUPABASE_SERVICE_ROLE_KEY 미설정" });
  }
  const { data, error } = await sb
    .from("control_commands")
    .select(CONTROL_COLUMNS)
    .order("created_at", { ascending: false })
    .limit(20);
  if (error) {
    return NextResponse.json({ commands: [], data_warning: "control_commands 조회 실패" }, { status: 503 });
  }
  return NextResponse.json({ commands: data || [] });
}

export async function POST(request: Request) {
  if (!(await isAdminAuthenticated())) {
    return NextResponse.json({ detail: "unauthorized" }, { status: 401 });
  }
  let body: { command_type?: unknown; payload?: unknown } = {};
  try {
    body = (await request.json()) as { command_type?: unknown; payload?: unknown };
  } catch {
    return NextResponse.json({ detail: "invalid json" }, { status: 400 });
  }
  if (!isControlCommand(body.command_type)) {
    return NextResponse.json({ detail: "command not allowed" }, { status: 400 });
  }
  const payload =
    body.payload && typeof body.payload === "object" && !Array.isArray(body.payload)
      ? (body.payload as Record<string, unknown>)
      : {};
  if (body.command_type === "PROMOTE_WEIGHT_CANDIDATE") {
    const candidateId = String(payload.candidate_id || "").trim();
    if (!candidateId || candidateId.length > 64) {
      return NextResponse.json({ detail: "candidate_id 필요" }, { status: 400 });
    }
  }
  const sb = getSupabaseAdmin();
  if (!sb) {
    return NextResponse.json({ detail: "SUPABASE_SERVICE_ROLE_KEY 미설정" }, { status: 503 });
  }
  const since = new Date(Date.now() - 60_000).toISOString();
  const dup = await sb
    .from("control_commands")
    .select("id")
    .eq("command_type", body.command_type)
    .eq("status", "PENDING")
    .gte("created_at", since)
    .limit(1);
  if (!dup.error && Array.isArray(dup.data) && dup.data.length > 0) {
    return NextResponse.json({ detail: "같은 명령이 이미 대기 중입니다." }, { status: 409 });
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
