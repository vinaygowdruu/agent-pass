@echo off
setlocal
cd /d "%~dp0"
docker info >nul 2>&1
if errorlevel 1 (
  echo Docker Desktop is not running. Start it, wait until it is ready, then run this file again.
  pause
  exit /b 1
)
echo Building. Only the first time is slow...
docker compose -f docker-compose.test.yml build -q test
if errorlevel 1 (
  echo The build failed. Copy the text above and send it to Claude.
  pause
  exit /b 1
)
docker compose -f docker-compose.test.yml run --rm test
docker compose -f docker-compose.test.yml down -v
pause
