@echo off
setlocal EnableExtensions
chcp 65001 >nul

if "%~1"=="api" goto :do_api
if "%~1"=="bot" goto :do_bot
if not exist "D:\CRAZYTOP\data" mkdir "D:\CRAZYTOP\data"
if "%BOT_DB%"=="" set "BOT_DB=D:\CRAZYTOP\data\bot.sqlite3"

cd /d "D:\CRAZYTOP" || (
    echo [LOI] Khong tim thay D:\CRAZYTOP
    pause
    exit /b 1
)

if not exist "D:\CRAZYTOP\data" mkdir "D:\CRAZYTOP\data"

REM 1. Bat API server (cua so rieng)
start "CRAZYTOP API (8100)" cmd /k ""%~f0" api"

timeout /t 3 /nobreak >nul

REM 2. Bat Telegram bot (cua so rieng)
start "CRAZYTOP BOT" cmd /k ""%~f0" bot"
exit /b 0

:do_api
cd /d "D:\CRAZYTOP"
call :load_env
set "PYTHONPATH=D:\CRAZYTOP"
set "CRAZYTOP_TOKEN="
set "PY_EXE=python"
if exist "D:\CRAZYTOP\.venv\Scripts\python.exe" set "PY_EXE=D:\CRAZYTOP\.venv\Scripts\python.exe"

:api_loop
"%PY_EXE%" -m uvicorn app.server:app --host 127.0.0.1 --port 8100
echo [API] Dung, thu lai sau 3s...
timeout /t 3 /nobreak >nul
goto api_loop

:do_bot
cd /d "D:\CRAZYTOP"
call :load_env
set "PYTHONPATH=D:\CRAZYTOP"
set "CRAZYTOP_API_URL=http://127.0.0.1:8100"
if not exist "D:\CRAZYTOP\data" mkdir "D:\CRAZYTOP\data"
set "BOT_DB=D:\CRAZYTOP\data\bot.sqlite3"
set "DB_PATH=%TEMP%\bot.sqlite3"
set "PY_EXE=python"
if exist "D:\CRAZYTOP\.venv\Scripts\python.exe" set "PY_EXE=D:\CRAZYTOP\.venv\Scripts\python.exe"

:bot_loop
"%PY_EXE%" -m bot.main
echo [BOT] Dung, thu lai sau 3s...
timeout /t 3 /nobreak >nul
goto bot_loop

:load_env
if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
        if not "%%A"=="" set "%%A=%%B"
    )
)
exit /b 0