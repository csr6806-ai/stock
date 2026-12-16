import { NextResponse } from "next/server";
import { verifyAdminPassword } from "@/lib/admin-auth";
import { adminCookieOptions, issueAdminToken } from "@/lib/admin-session";

export async function POST(request: Request) {
  let password = "";
  const contentType = request.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    const body = (await request.json().catch(() => ({}))) as { password?: string };
    password = String(body.password || "");
  } else {
    const form = await request.formData().catch(() => null);
    password = String(form?.get("password") || "");
  }

  if (!verifyAdminPassword(password)) {
    return NextResponse.json({ detail: "invalid credentials" }, { status: 401 });
  }

  const token = issueAdminToken();
  const res = NextResponse.json({ ok: true });
  const opts = adminCookieOptions(token);
  res.cookies.set(opts.name, opts.value, {
    httpOnly: opts.httpOnly,
    sameSite: opts.sameSite,
    secure: opts.secure,
    path: opts.path,
    maxAge: opts.maxAge,
  });
  return res;
}
