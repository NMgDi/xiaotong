@echo off
title XiaoTong - running at 127.0.0.1:9527
cd /d "%~dp0"

echo ============================================================
echo   XiaoTong (xiaotong) v1.0.1 - local single-service mode
echo   FastAPI serves the frontend at 127.0.0.1:9527
echo   Needs Python 3.10+ only. No Node.js, no conda.
echo ============================================================
echo.

rem ---- find a usable Python launcher ----
set "PYLAUNCH=python"
where python >nul 2>nul
if not errorlevel 1 goto HAS_PY
set "PYLAUNCH=py -3"
where py >nul 2>nul
if not errorlevel 1 goto HAS_PY
color 47
echo [ERROR] Python was not found on this computer.
echo.
echo Please install Python 3.10 or newer:  https://www.python.org/downloads/
echo IMPORTANT: on the first installer screen, CHECK "Add python.exe to PATH",
echo then double-click this file again.
echo.
pause
exit /b 1

:HAS_PY
if exist "backend\.venv\Scripts\python.exe" goto START_SERVER

echo First run: creating a private virtual environment for XiaoTong...
echo (downloads fastapi + uvicorn, needs internet, about 1-2 minutes)
echo.
%PYLAUNCH% -m venv backend\.venv
if exist "backend\.venv\Scripts\python.exe" goto VENV_OK
color 47
echo [ERROR] Could not create the virtual environment.
echo Common cause: "python" opens the Microsoft Store instead of running.
echo Install Python from python.org, CHECK "Add python.exe to PATH",
echo then run this file again.
echo.
pause
exit /b 1

:VENV_OK
"backend\.venv\Scripts\python" -m pip install -q --upgrade pip
"backend\.venv\Scripts\pip" install -q fastapi "uvicorn[standard]" httpx pydantic python-dotenv openai
if not errorlevel 1 goto DEPS_OK
color 47
echo [ERROR] Dependency installation failed. Check your internet, then retry.
echo If it keeps failing, run this single command manually (Tsinghua mirror):
echo.
echo   "backend\.venv\Scripts\pip" install -i https://pypi.tuna.tsinghua.edu.cn/simple fastapi "uvicorn[standard]" httpx pydantic python-dotenv openai
echo.
pause
exit /b 1

:DEPS_OK
echo Dependencies ready.

:START_SERVER
echo.
echo ============================================================
echo   XiaoTong is starting:  http://127.0.0.1:9527
echo   Access code:           xiaomeixiaotong
echo.
echo   - Browser opens automatically when the server is ready.
echo   - Keep this window OPEN. Closing it stops XiaoTong.
echo   - Stop manually: press Ctrl+C here.
echo ============================================================
echo.

rem wait until /health answers (max ~30 s), then open the default browser
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 60;$i++){try{$r=Invoke-WebRequest -Uri 'http://127.0.0.1:9527/health' -UseBasicParsing -TimeoutSec 2;if($r.StatusCode -eq 200){break}}catch{Start-Sleep -Milliseconds 500}};if($r.StatusCode -eq 200){Start-Process 'http://127.0.0.1:9527'}"

"backend\.venv\Scripts\python" -m uvicorn api.main:app --host 127.0.0.1 --port 9527 --app-dir backend

echo.
echo XiaoTong server stopped.
echo If this was unexpected, scroll up to read the error log,
echo or see README section 6 (FAQ).
pause
