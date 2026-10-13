@echo off
setlocal
cd /d "%~dp0"
rem UI preparation stage: open the current M7 window. Live hosting is not wired yet.
rem Switch the target to m7.host when the live integration is implemented.
if defined MAPLETOOL_PYTHON (
    "%MAPLETOOL_PYTHON%" -m m7.launcher %*
) else (
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" -m m7.launcher %*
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
