@echo off
title Claude Monitor - close this window to stop the server
cd /d "%~dp0"
start "" /b cmd /c "timeout /t 2 /nobreak >nul && start http://localhost:8787"
python claude_monitor.py
pause
