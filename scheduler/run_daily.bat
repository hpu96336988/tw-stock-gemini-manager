@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0\.."

if exist ".venv\Scripts\python.exe" (
    set "PY_EXE=.venv\Scripts\python.exe"
) else (
    set "PY_EXE=python"
)

if not exist "logs" mkdir "logs"
"%PY_EXE%" run_daily.py >> "logs\scheduler_daily.log" 2>&1
exit /b %ERRORLEVEL%
