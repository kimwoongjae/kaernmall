@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if errorlevel 1 goto failed

where.exe py.exe >nul 2>&1
if errorlevel 1 goto use_python
where.exe git.exe >nul 2>&1
if errorlevel 1 goto no_git
where.exe cloudflared.exe >nul 2>&1
if errorlevel 1 goto no_cloudflared

echo Starting KaeruMall local server. Keep this window open.
py.exe -3 "%~dp0local_server_manager.py"
goto server_finished

:use_python
where.exe python.exe >nul 2>&1
if errorlevel 1 goto no_python
where.exe git.exe >nul 2>&1
if errorlevel 1 goto no_git
where.exe cloudflared.exe >nul 2>&1
if errorlevel 1 goto no_cloudflared
echo Starting KaeruMall local server. Keep this window open.
python.exe "%~dp0local_server_manager.py"

:server_finished
set "SERVER_EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%SERVER_EXIT_CODE%"=="0" echo Server stopped with error code %SERVER_EXIT_CODE%.
pause
exit /b %SERVER_EXIT_CODE%

:no_python
echo Python Launcher was not found. Install Python 3 with the py launcher.
goto failed

:no_git
echo Git for Windows was not found.
goto failed

:no_cloudflared
echo Cloudflare Tunnel was not found. Install it with winget install --id Cloudflare.cloudflared
goto failed

:failed
pause
exit /b 1
