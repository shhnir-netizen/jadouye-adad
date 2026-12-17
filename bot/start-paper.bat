@echo off
title Jadouye Bot - Paper Mode (Free)
cd /d "%~dp0"

echo ============================================
echo    Jadouye Bot - Paper Mode (FREE)
echo ============================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python is not installed!
    echo Install it from python.org and CHECK "Add python.exe to PATH"
    pause
    exit /b 1
)

if not exist config.json copy config.example.json config.json >nul

echo Installing libraries (first time only, 1-3 minutes)...
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [WARN] Normal install failed - trying mirror server...
    python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
)

echo.
echo Starting paper trading... (Press Ctrl+C to stop)
echo.
python trading_bot.py --mode paper --config config.json
pause
