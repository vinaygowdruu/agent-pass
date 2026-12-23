@echo off
setlocal
cd /d "%~dp0"
docker info >nul 2>&1
if errorlevel 1 (
  echo Docker Desktop is not running. Start it, wait until it is ready, then run this file again.
  pause
  exit /b 1
)
echo This deletes the made-up passes, payments and bills of this demo. Your logins stay the same.
echo Press Ctrl+C to keep them.
pause
docker compose --profile play --profile agent --profile ops down -v
echo Done. Run "1 - Start.bat" for a fresh demo.
pause
