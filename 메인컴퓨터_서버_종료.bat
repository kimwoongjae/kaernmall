@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist "%~dp0메인컴퓨터_서버_종료.ps1" (
    echo 서버 종료 스크립트를 찾을 수 없습니다.
    pause
    exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0메인컴퓨터_서버_종료.ps1" -ManagerScript "%~dp0local_server_manager.py"
set "STOP_EXIT_CODE=%ERRORLEVEL%"
echo.
pause
exit /b %STOP_EXIT_CODE%
