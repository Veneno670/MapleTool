@echo off
chcp 65001 >nul
start "" wscript.exe "%~dp0启动主UI.vbs"
exit /b
