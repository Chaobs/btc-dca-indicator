@echo off
chcp 65001 >nul 2>&1
setlocal EnableExtensions
cd /d "%~dp0"
title BTC-DCA DingTou Indicator

REM ============================================================
REM  Bitcoin DCA Indicator Dashboard - one-click launcher
REM  Starts server.py, waits until ready, opens the dashboard.
REM  Closing this window stops the backend.
REM ============================================================

REM ---- 1. Find Python ----
set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY ( where py >nul 2>&1 && set "PY=py" )
if not defined PY ( where python3 >nul 2>&1 && set "PY=python3" )
if not defined PY (
  echo [ERROR] Python not found. Please install Python 3.8+ and add it to PATH.
  echo          Or run manually:  python server.py
  echo          Then open http://127.0.0.1:8000 in your browser.
  pause
  exit /b 1
)

set "PORT=8000"

REM ---- 2. Clean up a leftover server from a previous run ----
if exist .server.pid (
  for /f %%p in (.server.pid) do taskkill /pid %%p /f >nul 2>&1
  del /q .server.pid >nul 2>&1
)

REM ---- 3. If port already in use, just open the existing page ----
%PY% -c "import socket,sys; socket.create_connection(('127.0.0.1',%PORT%),1); sys.exit(0)" >nul 2>&1
if not errorlevel 1 (
  echo [INFO] Port %PORT% already in use - opening existing dashboard.
  goto :openpage
)

REM ---- 4. Start backend (minimized) and capture output to a log ----
echo [START] Launching backend with %PY% ...
start "" /min cmd /c "%PY% server.py > server_console.log 2>&1"

REM ---- 5. Wait for readiness (TCP probe, up to ~30s) ----
set "READY=0"
for /L %%n in (1,1,30) do (
  %PY% -c "import socket,sys; socket.create_connection(('127.0.0.1',%PORT%),1); sys.exit(0)" >nul 2>&1
  if not errorlevel 1 ( set "READY=1" & goto :openpage )
  timeout /t 1 >nul 2>&1
)

:openpage
if defined READY (
  echo [READY] Server is up. Opening dashboard...
) else (
  echo [WARN] Server not ready within 30s. See server_console.log for details.
)
start "" "http://127.0.0.1:%PORT%/"

echo.
echo ============================================================
echo   BTC-DCA Dashboard: http://127.0.0.1:%PORT%/
echo   Close this window to STOP the backend.
echo ============================================================
echo.
pause >nul

REM ---- 6. Cleanup on exit ----
echo [EXIT] Stopping backend...
if exist .server.pid (
  for /f %%p in (.server.pid) do taskkill /pid %%p /f >nul 2>&1
  del /q .server.pid >nul 2>&1
)
echo [EXIT] Done.
