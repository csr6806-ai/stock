import { createClient, type SupabaseClient } from "@supabase/supabase-js";

function readPublicEnv() {
  const url = (process.env.NEXT_PUBLIC_SUPABASE_URL ?? "").trim();
  const key = (process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? "").trim();
  return { url, key };
}

export function isSupabaseConfigured(): boolean {
  const { url, key } = readPublicEnv();
  return (
    Boolean(url) &&
    Boolean(key) &&
    url.startsWith("http") &&
    !url.includes("YOUR_PROJECT") &&
    !key.includes("YOUR_ANON")
  );
}

export function getSupabaseProjectRef(): string {
  const { url } = readPublicEnv();
  try {
    const host = new URL(url).hostname;
    return host.split(".")[0] || "";
  } catch {
    return "";
  }
}

export function getSupabaseProjectUrl(): string {
  return readPublicEnv().url.replace(/\/$/, "");
}

let anonClient: SupabaseClient | null = null;
let anonKey = "";

/** 공개 anon 클라이언트 (설정 점검·향후 Auth용). 민감 테이블 RLS로 차단됨. */
export function getSupabase(): SupabaseClient {
  const { url, key } = readPublicEnv();
  const configured = isSupabaseConfigured();
  const nextUrl = configured ? url : "https://placeholder.supabase.co";
  const nextKey = configured
    ? key
    : "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.placeholder";
  const fingerprint = `${nextUrl}::${nextKey}`;
  if (!anonClient || anonKey !== fingerprint) {
    anonClient = createClient(nextUrl, nextKey);
    anonKey = fingerprint;
  }
  return anonClient;
}

let serviceClient: SupabaseClient | null = null;
let serviceKey = "";

/** 서버 전용. service_role — 클라이언트 번들에 넣지 말 것. */
export function getSupabaseAdmin(): SupabaseClient | null {
  const url = (process.env.NEXT_PUBLIC_SUPABASE_URL ?? "").trim();
  const key = (process.env.SUPABASE_SERVICE_ROLE_KEY ?? "").trim();
  if (!url.startsWith("http") || !key || key.includes("YOUR_")) {
    return null;
  }
  const fingerprint = `${url}::${key}`;
  if (!serviceClient || serviceKey !== fingerprint) {
    serviceClient = createClient(url, key, {
      auth: { persistSession: false, autoRefreshToken: false },
    });
    serviceKey = fingerprint;
  }
  return serviceClient;
}

export function isServiceRoleConfigured(): boolean {
  return getSupabaseAdmin() !== null;
}
