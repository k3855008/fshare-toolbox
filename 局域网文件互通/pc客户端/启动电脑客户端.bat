@echo off
setlocal
set "DIR=%~dp0"
set "PYW=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not exist "%PYW%" (
  for /f "delims=" %%i in ('where pythonw.exe 2^>nul') do set "PYW=%%i"
)
if not exist "%PYW%" set "PYW=pythonw.exe"
start "FSharePC" "%PYW%" "%DIR%fshare_pc.py"
endlocal