@echo off
setlocal
cd /d "%~dp0"
docker info >nul 2>&1
if errorlevel 1 (
  echo Docker Desktop is not running. Start it, wait until it is ready, then run this file again.
  pause
  exit /b 1
)
set PY=
where python >nul 2>&1 && python -c "import sys" >nul 2>&1 && set PY=python
if not defined PY where py >nul 2>&1 && set PY=py
if not defined PY if exist "%USERPROFILE%\anaconda3\python.exe" set PY="%USERPROFILE%\anaconda3\python.exe"
if not defined PY (
  echo Python was not found, and this check needs it.
  pause
  exit /b 1
)
if not exist logs mkdir logs
set PYTHONUTF8=1
echo Installing a second copy from nothing, attacking it, practising seven incidents, then removing it.
echo Your demo is not touched. This takes several minutes...
%PY% checks\smoke.py > logs\fresh-install.txt 2>&1
chcp 65001 >nul
type logs\fresh-install.txt
%PY% checks\drill.py > logs\drill.txt 2>&1
type logs\drill.txt
pause
