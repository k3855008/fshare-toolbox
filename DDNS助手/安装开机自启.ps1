# 把 DDNS 助手装成开机自启（计划任务，登录即启动，不弹黑窗）
# 用法：右键 → 使用 PowerShell 运行；或在管理员 PowerShell 里执行本文件

$ErrorActionPreference = 'Stop'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyw = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\pythonw.exe'
if (-not (Test-Path $pyw)) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $pyw = $cmd.Source } else { throw '找不到 pythonw.exe，请先安装 Python 3' }
}
$script = Join-Path $dir 'ddns.py'
$name = 'DDNS助手'

$action = New-ScheduledTaskAction -Execute $pyw -Argument ('"' + $script + '" --no-browser') -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $name
Write-Output ("已安装开机自启：{0}，面板 http://127.0.0.1:8690" -f $name)
Write-Output ("取消自启：Unregister-ScheduledTask -TaskName '{0}' -Confirm:`$false" -f $name)
