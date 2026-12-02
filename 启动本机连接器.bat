@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" local_bridge.py %*
) else (
    python local_bridge.py %*
)
pause
