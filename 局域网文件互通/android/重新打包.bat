@echo off
chcp 65001 >nul
title FShare 安卓打包
cd /d "%~dp0"

rem 如 JDK / Android SDK / Gradle 不在默认位置，先设置好对应环境变量再运行本脚本
if not defined JAVA_HOME set "JAVA_HOME=%LOCALAPPDATA%\Android\jdk-17"
if not defined ANDROID_HOME set "ANDROID_HOME=%LOCALAPPDATA%\Android\sdk"
if not defined ANDROID_SDK_ROOT set "ANDROID_SDK_ROOT=%ANDROID_HOME%"
if not defined GRADLE_BAT set "GRADLE_BAT=gradle.bat"

if not exist "%JAVA_HOME%\bin\java.exe" (
  echo 找不到 JDK 17：%JAVA_HOME%
  echo 请设置 JAVA_HOME 后重试。
  pause
  exit /b 1
)
set "PATH=%JAVA_HOME%\bin;%PATH%"

echo 开始打包...
call "%GRADLE_BAT%" assembleRelease --no-daemon --console=plain
if errorlevel 1 (
  echo.
  echo 打包失败，看上面报错。
  pause
  exit /b 1
)

copy /y "app\build\outputs\apk\release\app-release.apk" "..\FShare_release.apk" >nul
echo.
echo 完成：..\FShare_release.apk
echo 记得同步 server\apps.json 里的版本号，App 才能收到更新提示。
pause
