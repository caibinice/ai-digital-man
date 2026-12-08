param(
    [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not $SkipBuild) {
    Write-Host "[1/2] Building Vue 3 frontend..." -ForegroundColor Cyan
    npm --prefix "$Root\web" run build
}

Write-Host "[2/2] Running Alembic migrations & starting Lin Zhixia Server at http://127.0.0.1:8000 ..." -ForegroundColor Cyan
Set-Location "$Root\server"
& "$Root\server\.venv\Scripts\alembic.exe" upgrade head
& "$Root\server\.venv\Scripts\uvicorn.exe" app.main:app --host 127.0.0.1 --port 8000 --workers 1
