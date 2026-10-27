@echo off
setlocal
for %%I in ("%~dp0..\..") do set "MAPLETOOL_ROOT=%%~fI"
cd /d "%MAPLETOOL_ROOT%"
if not defined MAPLETOOL_PYTHON set "MAPLETOOL_PYTHON=%MAPLETOOL_ROOT%\.venv\Scripts\python.exe"
if "%~1"=="" (
    "%MAPLETOOL_PYTHON%" -m src.ui.launcher --replay-latest
) else (
    "%MAPLETOOL_PYTHON%" -m src.ui.launcher --replay "%~1"
)
if errorlevel 1 pause
endlocal
