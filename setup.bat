@echo off
setlocal
title A-share Quant System Setup
cd /d "%~dp0"

python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.9+ was not found on PATH.
    echo Install Python and enable "Add Python to PATH".
    pause
    exit /b 1
)

python -m pip --version >nul 2>&1
if errorlevel 1 python -m ensurepip --upgrade

echo Installing the project in editable mode...
python -m pip install -e .
if errorlevel 1 (
    echo [ERROR] Installation failed.
    pause
    exit /b 1
)

python -c "import ashare_quant, flask, pandas, numpy; print('ashare_quant installation OK')"
if errorlevel 1 (
    echo [ERROR] Installation verification failed.
    pause
    exit /b 1
)

echo.
if exist "a_stock.db" (
    echo Database: a_stock.db found.
) else (
    echo Database: a_stock.db not found.
    echo Initialize with: python -m ashare_quant fetch-all
    echo Fundamentals:  python -m ashare_quant fetch-fundamentals
)

echo.
echo Common commands:
echo   python -m ashare_quant web
echo   python -m ashare_quant update-db
echo   python -m ashare_quant update-db --status
echo   python td9\td9_deep_filter.py
echo.
pause
