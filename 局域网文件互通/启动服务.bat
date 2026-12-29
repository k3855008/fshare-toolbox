@echo off
title FShare 局域网文件互通
cd /d "%~dp0server"

echo ============================================================
echo   FShare 电脑端
echo ============================================================
echo.

rem ---- 已经在跑：不再起第二个，直接打开界面 ----
netstat -ano | findstr /r /c:":8686 .*LISTENING" >nul
if not errorlevel 1 (
  echo 服务已经在运行，马上打开界面 http://127.0.0.1:8686/
  start "" "http://127.0.0.1:8686/"
  echo.
  echo 这个窗口 3 秒后自己关掉；要停服务请双击 停止服务.bat
  ping -n 4 127.0.0.1 >nul
  exit /b 0
)

rem ---- 找 Python：py -3 → python → 常见安装路径 ----
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"

if not defined PY (
  echo [错误] 这台电脑上没找到 Python。
  echo 请先装 Python 3.8 以上，安装时勾选 Add Python to PATH，再双击本文件。
  echo.
  pause
  exit /b 1
)

echo 使用解释器：%PY%
echo 3 秒后自动打开界面 http://127.0.0.1:8686/
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep 3; Start-Process 'http://127.0.0.1:8686/'"
echo 关闭这个窗口 = 停掉服务；要停服务也可以双击 停止服务.bat
echo ------------------------------------------------------------
echo.

%PY% fshare.py

echo.
echo ------------------------------------------------------------
echo [服务已停止] 退出码 %errorlevel%
echo 如果上面有红色报错（比如端口被占用、找不到文件），把内容截图发我。
pause
