@echo off
chcp 65001 >nul
set "PID="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /r /c:":8690 .*LISTENING"') do set "PID=%%a"
if not defined PID (
  echo DDNS 助手当前没有在运行。
  pause
  exit /b 0
)
taskkill /pid %PID% /t /f >nul
echo 已停止 DDNS 助手（进程 %PID%）。
pause
