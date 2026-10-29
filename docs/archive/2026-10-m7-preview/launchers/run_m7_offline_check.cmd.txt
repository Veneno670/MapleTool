@echo off
setlocal
for %%I in ("%~dp0..\..") do set "MAPLETOOL_ROOT=%%~fI"
cd /d "%MAPLETOOL_ROOT%"
if not defined MAPLETOOL_PYTHON set "MAPLETOOL_PYTHON=%MAPLETOOL_ROOT%\.venv\Scripts\python.exe"
"%MAPLETOOL_PYTHON%" -m src.ui.offline_check
if errorlevel 1 (
    echo M7 offline validation failed. See .runtime\m7\offline-report.json
    pause
    exit /b 1
)
echo M7 offline validation complete. See .runtime\m7\offline-report.json
pause
endlocal
