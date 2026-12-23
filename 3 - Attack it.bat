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
docker compose run --rm play attack
echo.
set /p N=Which attack, 1 to 10? 
docker compose run --rm play attack %N%
echo.
echo Look at the screens: Meera sees refusals in her history, and Imran sees the alerts.
echo After attack 10, Imran must press Restart.
pause
