import { cookies } from "next/headers";
import {
  ADMIN_COOKIE_NAME,
  issueAdminToken,
  verifyAdminToken,
} from "@/lib/admin-auth";

export async function isAdminAuthenticated(): Promise<boolean> {
  const jar = await cookies();
  return verifyAdminToken(jar.get(ADMIN_COOKIE_NAME)?.value);
}

export function adminCookieOptions(token: string) {
  const secure = (process.env.NEXT_PUBLIC_SITE_URL ?? "").startsWith("https");
  return {
    name: ADMIN_COOKIE_NAME,
    value: token,
    httpOnly: true,
    sameSite: "lax" as const,
    secure,
    path: "/",
    maxAge: 12 * 60 * 60,
  };
}

export { issueAdminToken, ADMIN_COOKIE_NAME };
