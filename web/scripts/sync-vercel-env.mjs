#!/usr/bin/env node
/**
 * .env.local 값을 Vercel Environment Variables에 등록합니다.
 *
 * 사용 (web/ 디렉터리에서):
 *   npx vercel login
 *   npx vercel link
 *   npm run sync:vercel-env
 */

import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

const ROOT = resolve(process.cwd());
const ENV_FILE = resolve(ROOT, ".env.local");

/** stock 대시보드에 필요한 키만 (결제·OAuth 제외) */
const KEYS = [
  "NEXT_PUBLIC_SUPABASE_URL",
  "NEXT_PUBLIC_SUPABASE_ANON_KEY",
  "SUPABASE_SERVICE_ROLE_KEY",
  "ADMIN_PASSWORD",
  "NEXT_PUBLIC_SITE_URL",
];

function parseEnv(content) {
  const map = {};
  for (const line of content.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq < 0) continue;
    const key = trimmed.slice(0, eq).trim();
    let value = trimmed.slice(eq + 1).trim();
    if (
      (value.startsWith('"') && value.endsWith('"')) ||
      (value.startsWith("'") && value.endsWith("'"))
    ) {
      value = value.slice(1, -1);
    }
    map[key] = value;
  }
  return map;
}

function runVercel(args, input) {
  return spawnSync("npx", ["vercel", ...args], {
    cwd: ROOT,
    input,
    encoding: "utf8",
    shell: true,
    stdio: ["pipe", "pipe", "pipe"],
  });
}

function whoami() {
  const r = runVercel(["whoami"]);
  if (r.status !== 0 || (r.stderr || "").includes("Logged out")) {
    return null;
  }
  return (r.stdout || "").trim();
}

if (!existsSync(ENV_FILE)) {
  console.error(".env.local 이 없습니다. cp .env.example .env.local 후 값을 채우세요.");
  process.exit(1);
}

const env = parseEnv(readFileSync(ENV_FILE, "utf8"));
const user = whoami();
if (!user) {
  console.error("Vercel 로그인이 필요합니다: npx vercel login");
  process.exit(1);
}

console.log(`Vercel 계정: ${user}`);

const environments = ["production", "preview", "development"];
let ok = 0;
let fail = 0;

for (const key of KEYS) {
  const value = env[key];
  if (!value || value.includes("YOUR_")) {
    console.warn(`skip ${key} (값 없음)`);
    continue;
  }

  for (const target of environments) {
    runVercel(["env", "rm", key, target, "--yes"]);
    const add = runVercel(["env", "add", key, target], `${value}\n`);
    if (add.status === 0) {
      console.log(`✓ ${key} → ${target}`);
      ok += 1;
    } else {
      console.error(`✗ ${key} → ${target}`);
      console.error(add.stderr || add.stdout);
      fail += 1;
    }
  }
}

console.log(`\n완료: 성공 ${ok}, 실패 ${fail}`);
if (fail > 0) process.exit(1);
console.log("Vercel 대시보드에서 Redeploy 한 번 실행해 주세요.");
