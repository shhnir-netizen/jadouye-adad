@echo off
setlocal
cd /d "%~dp0.."

if not exist ".venv" (
    echo Creating Python virtual environment...
    py -3 -m venv .venv
)

call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements-mt5.txt

if not exist ".env" (
    copy .env.example .env
    echo Created .env from .env.example. Please review it before running.
)

echo Installation complete. Next step: run scripts\run_check_mt5.bat
pause
