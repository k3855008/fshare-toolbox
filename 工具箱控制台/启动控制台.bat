@echo off
rem ============================================================
rem  Toolbox Console launcher (ASCII-only to avoid GBK/UTF-8 mix)
rem  Self-elevates to Administrator for service/firewall commands.
rem ============================================================
cd /d "%~dp0"

fltmc >nul 2>&1
if not errorlevel 1 goto elevated

echo Requesting administrator privileges, please click YES in UAC...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
exit /b

:elevated
echo Running as administrator. Stopping old console on port 8700 if any...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-NetTCPConnection -LocalPort 8700 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"
timeout /t 2 /nobreak >nul

set "PYW=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"

echo Starting Toolbox Console...
start "" "%PYW%" "console.py"

timeout /t 4 /nobreak >nul
start "" "http://127.0.0.1:8700"
exit /b 0
