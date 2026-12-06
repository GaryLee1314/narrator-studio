# 一键启动智能视频解说工作台并自动打开浏览器
Set-Location $PSScriptRoot

if (-not $env:GEMINI_API_KEY) {
    $userKey = [Environment]::GetEnvironmentVariable("GEMINI_API_KEY", "User")
    if ($userKey) {
        $env:GEMINI_API_KEY = $userKey
    }
}
# 纯本地自用模式允许服务端回退读取本机环境变量 GEMINI_API_KEY
$env:STUDIO_ALLOW_SERVER_KEY = "1"

Write-Host "正在启动工作台服务：http://127.0.0.1:8765" -ForegroundColor Cyan
Start-Process "http://127.0.0.1:8765"
uv run uvicorn app:app --host 127.0.0.1 --port 8765
