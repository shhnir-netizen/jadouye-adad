@echo off
cd /d "%~dp0\.."
".venv\Scripts\python.exe" cli.py check-mt5
pause
