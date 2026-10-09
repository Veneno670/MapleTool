@echo off
cd /d "%~dp0"
py -3 render.py %*
if errorlevel 1 pause
