@echo off
title 停止 FShare
set "PID="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /r /c:":8686 .*LISTENING"') do set "PID=%%a"
if not defined PID (
  echo FShare 现在没在运行。
  ping -n 4 127.0.0.1 >nul
  exit /b 0
)
taskkill /pid %PID% /f >nul
echo 已停止 FShare（进程 %PID%）。
ping -n 4 127.0.0.1 >nul
exit /b 0
