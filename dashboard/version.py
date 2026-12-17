"""FastAPI 대시보드 UI 버전 — 헤더·로그인에 `v{DASHBOARD_UI_VERSION}` 표기.

규칙:
- 의미 있는 UI/기능 배포(팩·핫픽스)마다 minor +0.1 (1.0 → 1.1 → …)
- 큰 개편만 major +1.0 (minor 0 리셋)
- Oracle FastAPI는 git pull 후 **대시보드/봇 재기동**이 있어야 반영됨
"""

DASHBOARD_UI_VERSION = "1.0"


def dashboard_version_label(version: str = DASHBOARD_UI_VERSION) -> str:
    return f"v{version}"
