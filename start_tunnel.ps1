# 一键启动工作台并开启 Cloudflare Tunnel 公网穿透
param(
    [string]$AccessToken = $env:STUDIO_ACCESS_TOKEN,
    [string]$TunnelToken = $env:CF_TUNNEL_TOKEN
)

Set-Location $PSScriptRoot

if (-not $env:GEMINI_API_KEY) {
    $userKey = [Environment]::GetEnvironmentVariable("GEMINI_API_KEY", "User")
    if ($userKey) { $env:GEMINI_API_KEY = $userKey }
}

if (-not $AccessToken) {
    $AccessToken = [Environment]::GetEnvironmentVariable("STUDIO_ACCESS_TOKEN", "User")
}
if (-not $AccessToken) {
    $inputToken = Read-Host "请设置公网访问口令（直接回车将随机生成 8 位口令，防止别人盗刷 Key）"
    if ([string]::IsNullOrWhiteSpace($inputToken)) {
        $AccessToken = -join ((48..57 + 97..122) | Get-Random -Count 8 | ForEach-Object { [char]$_ })
    } else {
        $AccessToken = $inputToken.Trim()
    }
}
$env:STUDIO_ACCESS_TOKEN = $AccessToken
Write-Host "本次公网访问口令: $AccessToken" -ForegroundColor Yellow

# 寻找 cloudflared 可执行文件
$cfCmd = Get-Command cloudflared -ErrorAction SilentlyContinue
$cfExe = if ($cfCmd) { $cfCmd.Source } elseif (Test-Path "C:\Program Files (x86)\cloudflared\cloudflared.exe") { "C:\Program Files (x86)\cloudflared\cloudflared.exe" } elseif (Test-Path "C:\Program Files\cloudflared\cloudflared.exe") { "C:\Program Files\cloudflared\cloudflared.exe" } else { $null }

if (-not $cfExe) {
    Write-Error "未找到 cloudflared，请先运行 winget install --id Cloudflare.cloudflared -e 后重开终端。"
    exit 1
}

# 后台拉起 FastAPI 本地服务
$serverProc = Start-Process -FilePath "uv" -ArgumentList "run", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", "8765" -WorkingDirectory $PSScriptRoot -PassThru -NoNewWindow
Start-Sleep -Seconds 2

try {
    if (-not $TunnelToken) {
        $TunnelToken = [Environment]::GetEnvironmentVariable("CF_TUNNEL_TOKEN", "User")
    }
    if ($TunnelToken) {
        Write-Host "正在使用 CF_TUNNEL_TOKEN 连接你的 Cloudflare 固定域名隧道..." -ForegroundColor Cyan
        & $cfExe tunnel --protocol http2 run --token $TunnelToken
    } else {
        Write-Host "未检测到 CF_TUNNEL_TOKEN，将为你启动临时免费测试隧道（按 Ctrl+C 停止）：" -ForegroundColor Cyan
        & $cfExe tunnel --protocol http2 --url http://127.0.0.1:8765
    }
} finally {
    if ($serverProc -and -not $serverProc.HasExited) {
        Stop-Process -Id $serverProc.Id -Force -ErrorAction SilentlyContinue
    }
}
