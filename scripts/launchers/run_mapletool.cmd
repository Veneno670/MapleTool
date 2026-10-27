@echo off
setlocal
for %%I in ("%~dp0..\..") do set "MAPLETOOL_ROOT=%%~fI"
cd /d "%MAPLETOOL_ROOT%"
rem Live host. Use --preview for the isolated frontend preview.
if defined MAPLETOOL_PYTHON (
    "%MAPLETOOL_PYTHON%" -m src.ui.host %*
) else (
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" -m src.ui.host %*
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
