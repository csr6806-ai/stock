"""FastAPI 대시보드 UI 버전 — 헤더·로그인에 `v{DASHBOARD_UI_VERSION}` 표기.

규칙:
- `v6.11` 형식 (major.minor, minor 는 두 자리)
- 의미 있는 소스 배포(팩·핫픽스)마다 minor +1 (6.10 → 6.11)
- 정본은 `utils/app_version.py` — 대시보드와 변경이력 알림이 같은 값을 쓴다
- Oracle FastAPI는 git pull 후 **대시보드 서비스 재기동**이 있어야 반영됨
  (`scripts/cloud_update.sh` 가 `dashboard/` 변경 시 `ai-stock-dashboard` 재시작)
"""

from utils.app_version import APP_VERSION, version_label

DASHBOARD_UI_VERSION = APP_VERSION


def dashboard_version_label(version: str = DASHBOARD_UI_VERSION) -> str:
    return version_label(version)
