@echo off
cd /d "%~dp0\.."
echo === Running Official Causal 5-Year Research Suite ===
".venv\Scripts\python.exe" cli.py research --timeframe H4 --oos-split 0.6 --risk standard --data-dir data --out logs\research_report.txt
echo.
echo Report saved to logs\research_report.txt
pause
