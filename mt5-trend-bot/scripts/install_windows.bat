@echo off
cd /d "%~dp0\.."
echo === Installing MT5 Trend Bot Environment ===
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements-mt5.txt
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo Created .env from .env.example (default EXECUTION_MODE=paper).
)
echo Installation complete.
echo Next steps:
echo   1. Ensure MetaTrader 5 is open and logged into your DEMO account.
echo   2. Run scripts\run_check_mt5.bat
echo   3. Run scripts\run_export_5y.bat
echo   4. Run scripts\run_research_5y.bat
pause
