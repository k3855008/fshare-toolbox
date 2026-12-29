# 开启 RustDesk 外网直连（配合 DDNS 域名 + IPv6）
# 必须以管理员身份运行；由同目录的 bat 自动提权调用。

$ErrorActionPreference = 'Stop'
$Domain = 'your-domain.example.com'   # 改成你自己的 DDNS 域名
$DirectPort = 21118
$ProbePort = 8686   # FShare，仅用于先验证 IPv6 入站是否通

function Set-TomlOptions {
    param([string]$Path, [hashtable]$Opt)

    $dir = Split-Path $Path -Parent
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    if (-not (Test-Path -LiteralPath $Path)) {
        [System.IO.File]::WriteAllText($Path, '', (New-Object System.Text.UTF8Encoding($false)))
    }

    # 第一步：确保存在 [options] 段
    $lines = [System.Collections.Generic.List[string]](Get-Content -LiteralPath $Path)
    $start = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i].Trim() -eq '[options]') { $start = $i; break }
    }
    if ($start -lt 0) {
        if ($lines.Count -gt 0 -and $lines[$lines.Count - 1].Trim() -ne '') { $lines.Add('') }
        $lines.Add('[options]')
    }

    # 第二步：重新定位 [options] 段范围（到下一个 [table] 为止）
    $start = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i].Trim() -eq '[options]') { $start = $i; break }
    }
    $end = $lines.Count
    for ($j = $start + 1; $j -lt $lines.Count; $j++) {
        $t = $lines[$j].Trim()
        if ($t.StartsWith('[') -and $t.EndsWith(']')) { $end = $j; break }
    }

    # 第三步：逐键替换，缺失的插到段尾
    foreach ($k in $Opt.Keys) {
        $pat = '^\s*' + [regex]::Escape($k) + '\s*='
        $replaced = $false
        for ($i = $start + 1; $i -lt $end; $i++) {
            if ($lines[$i] -match $pat) {
                $lines[$i] = "$k = '$($Opt[$k])'"
                $replaced = $true
                break
            }
        }
        if (-not $replaced) {
            $lines.Insert($end, "$k = '$($Opt[$k])'")
            $end++
        }
    }

    [System.IO.File]::WriteAllLines($Path, $lines, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "  已写入 $Path"
}

Write-Host '=== RustDesk DDNS 直连配置 ===' -ForegroundColor Cyan

# 1. 停服务后再改配置，避免服务退出时覆盖
Write-Host "`n[1/4] 重启 RustDesk 服务以加载直连配置..." -ForegroundColor Yellow
try {
    Stop-Service -Name RustDesk -Force -ErrorAction Stop
    Start-Sleep -Seconds 2
} catch {
    Write-Host "  停止服务失败：$($_.Exception.Message)" -ForegroundColor Red
}

$tomls = @(
    'C:\Windows\ServiceProfiles\LocalService\AppData\Roaming\RustDesk\config\RustDesk2.toml',
    (Join-Path $env:APPDATA 'RustDesk\config\RustDesk2.toml')
) | Select-Object -Unique

foreach ($f in $tomls) {
    if (Test-Path -LiteralPath $f) {
        Set-TomlOptions -Path $f -Opt @{
            'direct-server'      = 'Y'
            'direct-access-port' = "$DirectPort"
        }
    } else {
        Write-Host "  跳过不存在的配置：$f"
    }
}

try {
    Start-Service -Name RustDesk -ErrorAction Stop
} catch {
    Write-Host "  启动服务失败：$($_.Exception.Message)" -ForegroundColor Red
}

# 2. 防火墙
Write-Host "`n[2/4] 添加 Windows 防火墙入站规则..." -ForegroundColor Yellow
$fwRules = @(
    @{ Name = "RustDesk Direct $DirectPort (TCP-In)"; Port = $DirectPort },
    @{ Name = "FShare Probe $ProbePort (TCP-In)";     Port = $ProbePort }
)
foreach ($r in $fwRules) {
    if (-not (Get-NetFirewallRule -DisplayName $r.Name -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $r.Name -Direction Inbound -Protocol TCP `
            -LocalPort $r.Port -Action Allow -Profile Any | Out-Null
        Write-Host "  已放行 TCP $($r.Port)"
    } else {
        Write-Host "  规则已存在：$($r.Name)"
    }
}

# 3. 等待监听
Write-Host "`n[3/4] 等待 RustDesk 监听 $DirectPort ..." -ForegroundColor Yellow
$listening = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 500
    if (Get-NetTCPConnection -State Listen -LocalPort $DirectPort -ErrorAction SilentlyContinue) {
        $listening = $true; break
    }
}
$svc = Get-Service RustDesk -ErrorAction SilentlyContinue
Write-Host ("  服务状态：{0}；端口 {1}：{2}" -f `
    $(if ($svc) { $svc.Status } else { '未安装' }), `
    $DirectPort, `
    $(if ($listening) { '监听中' } else { '未监听（检查 RustDesk 设置里“允许直接 IP 访问”是否开启）' }))

# 4. 输出连接信息
Write-Host "`n[4/4] 连接信息" -ForegroundColor Yellow
$aaaa = (Resolve-DnsName $Domain -Type AAAA -ErrorAction SilentlyContinue |
         Where-Object { $_.IPAddress } | Select-Object -First 1).IPAddress
Write-Host "  DDNS 域名 : $Domain"
Write-Host "  IPv6(AAAA): $aaaa"
Write-Host "  手机主控端在“输入对方 ID”里填： $Domain`:$DirectPort" -ForegroundColor Green
Write-Host "  固定密码：使用你已设置的 RustDesk 永久密码"

Write-Host "`n--- 先验证 IPv6 入站（重要）---" -ForegroundColor Cyan
Write-Host "  手机关掉 Wi-Fi、只用移动数据，浏览器打开："
Write-Host "  http://$Domain`:$ProbePort" -ForegroundColor Green
Write-Host "  能打开 FShare 页面 = 路由器/光猫 IPv6 入站已通，RustDesk 同理可连。"
Write-Host "  若一直超时：需要到 TP-LINK/光猫后台关闭“IPv6 防火墙”或放行 $DirectPort、$ProbePort。"

Write-Host "`n完成。按任意键关闭..." -ForegroundColor DarkGray
$null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown')
