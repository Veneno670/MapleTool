@echo off
setlocal
cd /d "%~dp0"
rem 地图从本仓库相对路径加载；换地图在界面里用「打开地图」。
set "M7_MAP=%~dp0data\maps\103010000\map.json"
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
