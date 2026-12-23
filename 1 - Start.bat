@echo off
setlocal
cd /d "%~dp0"
docker info >nul 2>&1
if errorlevel 1 (
  echo Docker Desktop is not running. Start it, wait until it is ready, then run this file again.
  pause
  exit /b 1
)
echo Building. The first time takes a few minutes...
docker build -q --target app -t agent-pass . || goto failed
if not exist .env docker run --rm -u root -v "%cd%:/out" agent-pass python -m agent_pass.setup make-env /out/.env >nul || goto failed
docker compose up -d --wait gate console payer watcher || goto failed
echo.
echo Logins (name, then password):
findstr /b "PASSWORD_" .env
echo.
echo Meera and Arjun are customers. Imran is the bank's analyst.
echo Log in as Meera first and create a pass for Bill helper. Leave QuickCash Services unticked.
start http://127.0.0.1:8050
pause
exit /b 0
:failed
echo Something failed. Copy the text above and send it to Claude.
pause
