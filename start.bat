@echo off
chcp 65001 >nul
setlocal EnableExtensions

cd /d "%~dp0"

echo [ai-stock] 작업 폴더: %CD%
echo.

REM --- Python 3.10+ 찾기 (py launcher 우선) ---
set "PY_BOOT="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" 2>nul
if not errorlevel 1 set "PY_BOOT=py -3"

if not defined PY_BOOT (
    python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" 2>nul
    if not errorlevel 1 set "PY_BOOT=python"
)

if not defined PY_BOOT (
    python3 -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" 2>nul
    if not errorlevel 1 set "PY_BOOT=python3"
)

if not defined PY_BOOT (
    echo Python 3.10 이상을 찾을 수 없습니다.
    echo Microsoft Store/Python.org에서 설치 후 다시 실행하거나, PATH에 python을 등록해 주세요.
    pause
    exit /b 1
)

echo [ai-stock] 사용 Python: %PY_BOOT%
echo.

REM --- 프로젝트 로컬 가상환경 (.venv) ---
set "VENV_PY=%CD%\.venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo [ai-stock] 가상환경 .venv 생성 중...
    %PY_BOOT% -m venv .venv
    if errorlevel 1 (
        echo venv 생성에 실패했습니다.
        pause
        exit /b 1
    )
)

if not exist "%VENV_PY%" (
    echo .venv\Scripts\python.exe 를 찾을 수 없습니다.
    pause
    exit /b 1
)

echo [ai-stock] pip 의존성 설치/갱신...
"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo 라이브러리 설치에 실패했습니다.
    pause
    exit /b 1
)

echo.
echo [ai-stock] main.py 실행... ^(기동 시 origin/main pull 후 시작 · 종료: Ctrl+C^)
echo.

"%VENV_PY%" main.py
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo [ai-stock] 종료 코드: %EXIT_CODE%
) else (
    echo [ai-stock] 프로그램이 종료되었습니다.
)
pause
exit /b %EXIT_CODE%
