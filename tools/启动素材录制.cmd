@echo off
setlocal
for %%I in ("%~dp0..") do set "MAPLETOOL_ROOT=%%~fI"
cd /d "%MAPLETOOL_ROOT%"
if defined MAPLETOOL_PYTHON (set "PY=%MAPLETOOL_PYTHON%") else (set "PY=.venv\Scripts\python.exe")
"%PY%" -m tools.recorder.record %*
pause
