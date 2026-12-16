@echo off
setlocal
cd /d "%~dp0.."
call .venv\Scripts\activate.bat
python cli.py check-mt5
pause
