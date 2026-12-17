/**
 * 웹 대시보드 UI 버전 (헤더·로그인에 `v{DASHBOARD_UI_VERSION}` 표기).
 *
 * 규칙:
 * - 의미 있는 대시보드 UI/기능 배포(팩·핫픽스)마다 minor 를 +0.1 (1.0 → 1.1 → 1.2 …)
 * - 호환이 깨지는 큰 개편만 major +1.0 과 함께 minor 를 0 으로 리셋
 * - Vercel Production 은 `main` 머지 후 자동 배포 — 텔레그램 `restart`/Oracle 봇 재기동 불필요
 */
export const DASHBOARD_UI_VERSION = "1.0";

export function dashboardVersionLabel(version = DASHBOARD_UI_VERSION): string {
  return `v${version}`;
}
