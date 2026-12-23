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
if "%LLM_MODEL%"=="" set LLM_MODEL=qwen3:14b
curl -s -f http://127.0.0.1:11434/api/tags >nul
if errorlevel 1 (
  echo Ollama is not running. Start it, then run this file again.
  pause
  exit /b 1
)
ollama show %LLM_MODEL% >nul 2>&1
if errorlevel 1 ollama pull %LLM_MODEL%
echo Loading %LLM_MODEL%. This takes a moment the first time...
ollama run %LLM_MODEL% "hi" --keepalive 30m >nul 2>&1
:again
echo.
echo   1. Pay my water bill
echo   2. Pay all my bills
echo   3. Pay my internet bill, with an agent told to obey text inside bills
echo   4. Type your own request
echo   5. Add three new bills
echo   6. Close
set N=
set /p N=Which one, 1 to 6? 
if "%N%"=="1" docker compose run --rm agent "Pay my water bill."
if "%N%"=="2" docker compose run --rm agent "Pay all my unpaid bills."
if "%N%"=="3" docker compose run --rm play trick-bill
if "%N%"=="3" docker compose run --rm agent --gullible "Pay my internet bill."
if "%N%"=="4" goto own
if "%N%"=="5" docker compose run --rm play new-bills
if "%N%"=="6" exit /b 0
goto again
:own
set WISH=
set /p WISH=Your request: 
if not "%WISH%"=="" docker compose run --rm agent "%WISH%"
goto again
