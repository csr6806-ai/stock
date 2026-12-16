import { NextResponse } from "next/server";
import { isAdminPasswordConfigured } from "@/lib/admin-auth";
import {
  getSupabaseProjectRef,
  getSupabaseProjectUrl,
  isServiceRoleConfigured,
  isSupabaseConfigured,
} from "@/lib/supabase";

/**
 * 설정 점검용 (시크릿 값은 노출하지 않음)
 * GET /api/setup/status
 */
export async function GET() {
  const projectUrl = getSupabaseProjectUrl();
  const projectRef = getSupabaseProjectRef();
  const siteUrl = (process.env.NEXT_PUBLIC_SITE_URL ?? "").replace(/\/$/, "");
  const key = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? "";
  const keyKind = key.startsWith("sb_publishable_")
    ? "publishable"
    : key.startsWith("eyJ")
      ? "legacy_anon_jwt"
      : key
        ? "unknown"
        : "missing";

  return NextResponse.json({
    supabase: {
      configured: isSupabaseConfigured(),
      serviceRoleConfigured: isServiceRoleConfigured(),
      projectUrl: projectUrl || null,
      projectRef: projectRef || null,
      keyKind,
    },
    vercelEnv: {
      NEXT_PUBLIC_SUPABASE_URL: Boolean(projectUrl),
      NEXT_PUBLIC_SUPABASE_ANON_KEY: Boolean(key),
      SUPABASE_SERVICE_ROLE_KEY: isServiceRoleConfigured(),
      ADMIN_PASSWORD: isAdminPasswordConfigured(),
      NEXT_PUBLIC_SITE_URL: Boolean(siteUrl),
    },
    siteUrl: siteUrl || null,
    nextActions: [
      "별도 Supabase 프로젝트에서 supabase/schema.sql → grants.sql 실행",
      "web/.env.local 에 URL·anon·service_role·ADMIN_PASSWORD·SITE_URL 채우기",
      "npx vercel login && npx vercel link && npm run sync:vercel-env → Redeploy",
      "Python 워커: SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY 로 utils.supabase_sync push",
    ],
  });
}
