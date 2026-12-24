/**
 * 웹 대시보드 UI 버전 (헤더·로그인에 `v{DASHBOARD_UI_VERSION}` 표기).
 *
 * 규칙:
 * - 이번 버전부터 `v0.5.002` 형식 (major.minor.patch, patch 는 세 자리)
 * - 의미 있는 대시보드 UI/기능 배포마다 patch +1 (0.5.002 → 0.5.003)
 * - 운영 정본은 FastAPI `dashboard/version.py` — 여기 값과 맞춰 둔다
 * - Vercel(`web/`)은 보조면: `main` 머지 후 자동 배포(봇 재기동 불필요)
 */
export const DASHBOARD_UI_VERSION = "0.5.002";

export function dashboardVersionLabel(version = DASHBOARD_UI_VERSION): string {
  return `v${version}`;
}
