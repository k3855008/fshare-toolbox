$ErrorActionPreference = 'Stop'
# 如 JDK / Android SDK / Gradle 不在默认位置，先设置好对应环境变量再运行本脚本
if (-not $env:JAVA_HOME) { $env:JAVA_HOME = Join-Path $env:LOCALAPPDATA 'Android\jdk-17' }
if (-not $env:ANDROID_HOME) { $env:ANDROID_HOME = Join-Path $env:LOCALAPPDATA 'Android\sdk' }
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
$env:PATH = "$env:JAVA_HOME\bin;" + $env:PATH
if (-not $env:GRADLE_BAT) { $env:GRADLE_BAT = 'gradle.bat' }

$proj = $PSScriptRoot
& $env:GRADLE_BAT -p $proj assembleRelease --no-daemon --console=plain
if ($LASTEXITCODE -ne 0) { throw "gradle 失败，退出码 $LASTEXITCODE" }

$apk = Join-Path $proj 'app\build\outputs\apk\release\app-release.apk'
if (-not (Test-Path -LiteralPath $apk)) { throw "没有生成 APK：$apk" }

$out = Join-Path (Split-Path $proj -Parent) 'FShare_web_release.apk'
Copy-Item -LiteralPath $apk -Destination $out -Force
Get-Item -LiteralPath $out | Select-Object FullName, Length, LastWriteTime | Format-List
