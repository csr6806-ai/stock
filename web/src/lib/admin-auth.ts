export const ADMIN_COOKIE_NAME = "ai-stock-admin-session";

export function getAdminPassword(): string {
  return (process.env.ADMIN_PASSWORD ?? "").trim();
}

export function isAdminPasswordConfigured(): boolean {
  return Boolean(getAdminPassword());
}

export function verifyAdminPassword(input: string): boolean {
  const expected = getAdminPassword();
  if (!expected) return false;
  return input.trim() === expected;
}

/** 단순 서명 토큰 (HMAC 대용 — 비밀=ADMIN_PASSWORD 기반 base64) */
export function issueAdminToken(): string {
  const ts = Date.now().toString(36);
  const payload = `ok.${ts}`;
  const sig = Buffer.from(`${payload}:${getAdminPassword()}`).toString("base64url");
  return `${payload}.${sig}`;
}

export function verifyAdminToken(token: string | undefined | null): boolean {
  if (!token || !getAdminPassword()) return false;
  const parts = token.split(".");
  if (parts.length < 3) return false;
  const payload = `${parts[0]}.${parts[1]}`;
  const sig = parts.slice(2).join(".");
  const expected = Buffer.from(`${payload}:${getAdminPassword()}`).toString("base64url");
  if (sig !== expected) return false;
  const ts = parseInt(parts[1], 36);
  if (!Number.isFinite(ts)) return false;
  // 12시간
  return Date.now() - ts < 12 * 60 * 60 * 1000;
}
