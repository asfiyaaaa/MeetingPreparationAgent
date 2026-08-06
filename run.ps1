# Launches all three tiers, each in its own window on its own port.
#   .\run.ps1
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$python = Join-Path $root "venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Error "venv not found. Run: python -m venv venv; .\venv\Scripts\python.exe -m pip install -r requirements.txt"
}

function Start-Tier($title, $module) {
    Start-Process powershell -ArgumentList @(
        "-NoExit", "-Command",
        "`$host.UI.RawUI.WindowTitle='$title'; Set-Location '$root'; & '$python' -m $module"
    )
}

Write-Host "Starting MCP server (SSE)  -> http://127.0.0.1:8100/sse"
Start-Tier "MCP Server :8100" "mcp_server.server"

# Give the MCP server a moment to bind before the backend dials it.
Start-Sleep -Seconds 3

Write-Host "Starting Backend API       -> http://127.0.0.1:8000"
Start-Tier "Backend :8000" "backend.app"

Start-Sleep -Seconds 2

Write-Host "Starting Frontend          -> http://127.0.0.1:3000"
Start-Tier "Frontend :3000" "frontend.serve"

Write-Host ""
Write-Host "All three tiers launched. Open http://127.0.0.1:3000" -ForegroundColor Green
Write-Host "Logs: $(Join-Path $root 'logs')  (*.error.log holds warnings and errors only)" -ForegroundColor DarkGray
