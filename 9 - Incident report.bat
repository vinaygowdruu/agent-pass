@echo off
setlocal
cd /d "%~dp0"
docker info >nul 2>&1
if errorlevel 1 (
  echo Docker Desktop is not running. Start it, wait until it is ready, then run this file again.
  pause
  exit /b 1
)
if not exist .env (
  echo Run "1 - Start.bat" first.
  pause
  exit /b 1
)
chcp 65001 >nul
docker compose run --rm ops report
pause
