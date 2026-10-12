@echo off
setlocal
cd /d "%~dp0"
if not defined MAPLETOOL_PYTHON set "MAPLETOOL_PYTHON=%~dp0.venv\Scripts\python.exe"
"%MAPLETOOL_PYTHON%" -m m7.offline_check
if errorlevel 1 (
    echo M7 offline validation failed. See .runtime\m7\offline-report.json
    pause
    exit /b 1
)
echo M7 offline validation complete. See .runtime\m7\offline-report.json
pause
endlocal
