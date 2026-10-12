@echo off
setlocal
cd /d "%~dp0"
set "M7_MAP=%~dp0data\maps\103010000\map.json"
rem This local asset fallback is read-only. A different map can be opened in the UI.
if exist "C:\Users\49703\Documents\Claude\MapleTool\data\maps\103010000\scene.png" set "M7_MAP=C:\Users\49703\Documents\Claude\MapleTool\data\maps\103010000\map.json"
if defined MAPLETOOL_PYTHON (
    "%MAPLETOOL_PYTHON%" -m m7.launcher --patrol-editor --map "%M7_MAP%"
) else (
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" -m m7.launcher --patrol-editor --map "%M7_MAP%"
    ) else (
        echo Set MAPLETOOL_PYTHON to the project Python executable.
        pause
        exit /b 1
    )
)
if errorlevel 1 pause
endlocal
