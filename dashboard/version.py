"""FastAPI 대시보드 UI 버전 — 헤더·로그인에 `v{DASHBOARD_UI_VERSION}` 표기.

규칙:
- 이번 버전부터 `v0.5.002` 형식 (major.minor.patch, patch 는 세 자리)
- 의미 있는 UI/기능 배포(팩·핫픽스)마다 patch +1 (0.5.002 → 0.5.003)
- 기능 묶음이 바뀌면 minor +1, 호환이 깨지는 개편만 major +1
- Oracle FastAPI는 git pull 후 **대시보드 서비스 재기동**이 있어야 반영됨
  (`scripts/cloud_update.sh` 가 `dashboard/` 변경 시 `ai-stock-dashboard` 재시작)
"""

DASHBOARD_UI_VERSION = "0.5.002"


def dashboard_version_label(version: str = DASHBOARD_UI_VERSION) -> str:
    return f"v{version}"
