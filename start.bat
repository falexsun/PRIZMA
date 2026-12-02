@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo === Content Tracker Start ===
where docker >nul 2>nul
if errorlevel 1 (
    echo [start] Install Docker Desktop, then run setup.bat for the first installation.
    goto failed
)
if not exist .env (
    echo [start] The project is not configured. Run setup.bat first.
    goto failed
)

docker info >nul 2>nul
if errorlevel 1 (
    echo [start] Starting Docker Desktop and waiting for the engine...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$desktop=Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'; if (!(Test-Path -LiteralPath $desktop)) { exit 1 }; Start-Process -FilePath $desktop -WindowStyle Hidden; $deadline=(Get-Date).AddSeconds(120); do { docker info *> $null; if ($LASTEXITCODE -eq 0) { exit 0 }; Start-Sleep -Seconds 3 } while ((Get-Date) -lt $deadline); exit 1"
    if errorlevel 1 (
        echo [start] Docker is not ready. Open Docker Desktop and try again.
        goto failed
    )
)

echo [start] Starting existing containers and checking readiness...
docker compose up -d --no-build --wait --wait-timeout 180
if errorlevel 1 (
    echo [start] Startup failed. If images are missing, run setup.bat.
    docker compose ps -a
    goto failed
)

echo [start] Ready: http://localhost:5000
if /I not "%~1"=="--no-browser" start "" "http://localhost:5000"
exit /b 0

:failed
if /I not "%~1"=="--no-browser" pause
exit /b 1
