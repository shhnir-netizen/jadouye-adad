@echo off
cd /d "%~dp0\.."
echo === Exporting 5+ years of closed H4 bars from MT5 ===
".venv\Scripts\python.exe" cli.py export-mt5-multi --timeframe H4 --bars 10000 --data-dir data
echo.
echo Done. Next step: run scripts\run_research_5y.bat
pause
