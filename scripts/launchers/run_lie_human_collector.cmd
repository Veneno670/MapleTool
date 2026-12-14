@echo off
setlocal
for %%I in ("%~dp0..\..") do set "MAPLETOOL_ROOT=%%~fI"
cd /d "%MAPLETOOL_ROOT%"
rem Launch MapleTool lie-detector human trajectory collector & video recorder.
if defined MAPLETOOL_PYTHON (
    "%MAPLETOOL_PYTHON%" -m scripts.lie_human.collector %*
) else (
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" -m scripts.lie_human.collector %*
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
