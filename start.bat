@echo off
setlocal
title A-share Quant System
cd /d "%~dp0"

set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
set "PYTHONPATH=%CD%\src;%PYTHONPATH%"

python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.9+ was not found on PATH.
    echo Install Python and enable "Add Python to PATH".
    pause
    exit /b 1
)

if not exist "a_stock.db" (
    echo [ERROR] a_stock.db was not found in %CD%.
    pause
    exit /b 1
)

python -c "import ashare_quant, flask, pandas, numpy, vectorbt, apscheduler, requests" >nul 2>&1
if errorlevel 1 (
    echo Installing the project and runtime dependencies...
    python -m pip install -e .
    if errorlevel 1 (
        echo [ERROR] Installation failed.
        pause
        exit /b 1
    )
)

echo Starting http://localhost:5000
echo Press Ctrl+C to stop the service.
start "" /min cmd /c "timeout /t 8 >nul & start http://localhost:5000"
python -m ashare_quant web

echo.
echo Service stopped.
pause
