@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

where py >nul 2>&1
if errorlevel 1 (
    echo Python Launcher (py) 를 찾을 수 없습니다. Python 3를 설치해주세요.
    pause
    exit /b 1
)

where git >nul 2>&1
if errorlevel 1 (
    echo Git을 찾을 수 없습니다. Git for Windows를 설치해주세요.
    pause
    exit /b 1
)

where cloudflared >nul 2>&1
if errorlevel 1 (
    echo Cloudflare Tunnel cloudflared를 찾을 수 없습니다.
    echo 설치 명령: winget install --id Cloudflare.cloudflared
    pause
    exit /b 1
)

echo 카에루몰 메인 컴퓨터 서버를 시작합니다.
echo 이 창을 닫거나 Ctrl+C를 누르면 서버와 외부 주소가 종료됩니다.
py -3 local_server_manager.py
set "SERVER_EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%SERVER_EXIT_CODE%"=="0" echo 서버가 오류 코드 %SERVER_EXIT_CODE% 로 종료되었습니다.
pause
exit /b %SERVER_EXIT_CODE%
