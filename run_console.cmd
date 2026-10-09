@echo off
rem 以管理员权限启动 MapleTool 控制台（游戏以管理员运行，非管理员进程的按键会被系统丢弃）
cd /d "%~dp0"
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs -WorkingDirectory '%~dp0'"
    exit /b
)
".venv\Scripts\python.exe" -m src.app
if errorlevel 1 pause
