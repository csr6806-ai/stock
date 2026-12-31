"""프로그램·대시보드 공통 버전.

표기: v5.72 형식 (major.minor, minor 는 두 자리).
의미 있는 소스 배포마다 minor +1 (5.72 → 5.73).
대시보드 헤더와 변경이력 알림이 같은 값을 쓴다.
"""

APP_VERSION = "5.72"


def version_label(version: str = APP_VERSION) -> str:
    return f"v{version}"
