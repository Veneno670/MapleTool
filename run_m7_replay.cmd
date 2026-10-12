@echo off
setlocal
cd /d "%~dp0"
if not defined MAPLETOOL_PYTHON set "MAPLETOOL_PYTHON=%~dp0.venv\Scripts\python.exe"
if "%~1"=="" (
    "%MAPLETOOL_PYTHON%" -m m7.app --replay-latest
) else (
    "%MAPLETOOL_PYTHON%" -m m7.app --replay "%~1"
)
if errorlevel 1 pause
endlocal
