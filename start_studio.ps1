# 一键启动智能视频解说工作台并自动打开浏览器
Set-Location $PSScriptRoot

if (-not $env:GEMINI_API_KEY) {
    $userKey = [Environment]::GetEnvironmentVariable("GEMINI_API_KEY", "User")
    if ($userKey) {
        $env:GEMINI_API_KEY = $userKey
    }
}

Write-Host "正在启动工作台服务：http://127.0.0.1:8765" -ForegroundColor Cyan
Start-Process "http://127.0.0.1:8765"
uv run uvicorn app:app --host 127.0.0.1 --port 8765
