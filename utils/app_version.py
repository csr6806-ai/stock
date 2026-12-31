"""프로그램·대시보드 공통 버전.

표기: v5.44 형식 (major.minor, minor 는 두 자리).
의미 있는 소스 배포마다 minor +1 (5.44 → 5.45).
대시보드 헤더와 변경이력 알림이 같은 값을 쓴다.
"""

APP_VERSION = "5.44"


def version_label(version: str = APP_VERSION) -> str:
    return f"v{version}"
