@echo off
setlocal
title BiliFeed Server
cd /d "%~dp0"

set PORT=5000
set URL=http://127.0.0.1:%PORT%

where python >nul 2>&1
if errorlevel 1 goto NO_PYTHON

python -c "import socket,sys; s=socket.socket(); s.settimeout(0.5); sys.exit(0 if s.connect_ex(('127.0.0.1', 5000))==0 else 1)" >nul 2>&1
if not errorlevel 1 goto ALREADY_RUNNING

echo ============================================================
echo  Starting BiliFeed on %URL% ...
echo  Browser will open automatically in ~2 seconds.
echo  Close this window or press Ctrl+C to stop.
echo ============================================================

start "" /b python -c "import time,webbrowser; time.sleep(1.8); webbrowser.open('http://127.0.0.1:5000')"
python blibili_by_ai_newer.py
if errorlevel 1 goto CRASHED
goto END

:ALREADY_RUNNING
echo BiliFeed is already running. Opening %URL% ...
python -c "import webbrowser; webbrowser.open('http://127.0.0.1:5000')"
goto END

:NO_PYTHON
echo [ERROR] python not found in PATH.
pause
goto END

:CRASHED
echo.
echo [ERROR] BiliFeed exited unexpectedly. See output above.
pause

:END
endlocal
