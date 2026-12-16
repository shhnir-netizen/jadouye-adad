@echo off
setlocal
cd /d "%~dp0.."
call .venv\Scripts\activate.bat

:loop
echo [%DATE% %TIME%] Starting EUR/GBP Trading Bot...
python cli.py run
set EXITCODE=%ERRORLEVEL%
echo [%DATE% %TIME%] Bot exited with code %EXITCODE%.
if "%EXITCODE%"=="0" goto end
echo Restarting in 15 seconds... (Press Ctrl+C to cancel)
timeout /t 15 /nobreak >nul
goto loop

:end
endlocal
