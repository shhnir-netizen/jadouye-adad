@echo off
chcp 65001 >nul
title Jadouye Bot - Paper Mode
cd /d "%~dp0"

echo ============================================
echo   ربات فرمول برد 70%% - حالت کاغذی (رایگان)
echo ============================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo [خطا] پایتون نصب نیست!
    echo از سایت python.org نصب کنید و تیک گزینه "Add python.exe to PATH" را بزنید.
    pause
    exit /b 1
)

if not exist config.json copy config.example.json config.json >nul

echo در حال نصب/به‌روزرسانی کتابخانه‌ها...
python -m pip install -r requirements.txt -q

echo.
echo شروع معامله‌ی کاغذی... (برای توقف: Ctrl+C)
echo.
python trading_bot.py --mode paper --config config.json
pause
