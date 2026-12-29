@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe
if not exist "%PY%" set PY=pythonw
for /f %%i in ('where pythonw.exe 2^>nul') do set PYW=%%i
if not defined PYW (
  echo 没找到 pythonw.exe，直接用 python 前台启动（关掉窗口就停了）
  "%PY%" "%~dp0ddns.py"
  goto :eof
)
start "" "%PYW%" "%~dp0ddns.py"
timeout /t 2 >nul
start "" http://127.0.0.1:8690
