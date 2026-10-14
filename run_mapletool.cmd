@echo off
setlocal
cd /d "%~dp0"
rem Live host. Use --preview for the isolated frontend preview.
if defined MAPLETOOL_PYTHON (
    "%MAPLETOOL_PYTHON%" -m m7.host %*
) else (
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" -m m7.host %*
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
