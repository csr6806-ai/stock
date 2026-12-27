/**
 * 웹 대시보드 UI 버전 (헤더·로그인에 `v{DASHBOARD_UI_VERSION}` 표기).
 *
 * 규칙:
 * - `v5.14` 형식 (major.minor, minor 는 두 자리)
 * - 의미 있는 소스 배포마다 minor +1 (5.14 → 5.15)
 * - 운영 정본은 `utils/app_version.py` — 여기 값과 맞춰 둔다
 * - Vercel(`web/`)은 보조면: `main` 머지 후 자동 배포(봇 재기동 불필요)
 */
export const DASHBOARD_UI_VERSION = "5.14";

export function dashboardVersionLabel(version = DASHBOARD_UI_VERSION): string {
  return `v${version}`;
}
