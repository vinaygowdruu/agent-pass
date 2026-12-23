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
if not exist logs mkdir logs
echo.
echo Scoring %LLM_MODEL% on 148 requests. This takes about ten minutes. Every line appears in logs\score.txt.
docker build -q --target app -t agent-pass . >nul || goto failed
docker compose run --rm -T --no-deps --entrypoint python agent -m evals.score > logs\score.txt 2> logs\score-errors.txt || goto failed
findstr /b "SUMMARY" logs\score.txt
echo Done.
if not "%1"=="nopause" pause
exit /b 0
:failed
type logs\score-errors.txt
echo Something failed. Copy the text above and send it to Claude.
if not "%1"=="nopause" pause
