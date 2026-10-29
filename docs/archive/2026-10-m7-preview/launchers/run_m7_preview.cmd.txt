@echo off
setlocal
for %%I in ("%~dp0..\..") do set "MAPLETOOL_ROOT=%%~fI"
cd /d "%MAPLETOOL_ROOT%"
if defined MAPLETOOL_PYTHON (
    "%MAPLETOOL_PYTHON%" -m src.ui.launcher --demo
) else (
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" -m src.ui.launcher --demo
    ) else (
        echo M7 requires the project Python environment.
        echo Set MAPLETOOL_PYTHON to a Python executable with PySide6, OpenCV, NumPy and PyYAML.
        pause
        exit /b 1
    )
)
if errorlevel 1 pause
endlocal

