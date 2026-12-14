@echo off
setlocal
for %%I in ("%~dp0..\..") do set "MAPLETOOL_ROOT=%%~fI"
cd /d "%MAPLETOOL_ROOT%"
rem Read-only session history, no hardware or elevation.
if defined MAPLETOOL_PYTHON (
    "%MAPLETOOL_PYTHON%" -m src.ui.workspace.history %*
) else (
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" -m src.ui.workspace.history %*
    ) else (
        echo MapleTool requires the project Python environment.
        echo Set MAPLETOOL_PYTHON to a Python executable with the project dependencies.
        pause
        exit /b 1
    )
)
set "MAPLETOOL_EXIT_CODE=%errorlevel%"
if not "%MAPLETOOL_EXIT_CODE%"=="0" pause
exit /b %MAPLETOOL_EXIT_CODE%
