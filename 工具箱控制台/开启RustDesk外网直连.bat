@echo off
rem RustDesk DDNS direct-connect setup: self-elevate and run PowerShell script.
cd /d "%~dp0"

fltmc >nul 2>&1
if errorlevel 1 (
  echo Requesting administrator permission...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0rustdesk_direct.ps1"
exit /b
