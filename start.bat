@echo off
title A股多策略选股系统 - 一键启动
cd /d "%~dp0"

echo ============================================================
echo   A股多策略选股系统 - 一键启动
echo ============================================================
echo.

python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [X] 未检测到 Python，请先安装 Python 3.9+
    echo     下载: https://www.python.org/downloads/  ^(安装时勾选 Add Python to PATH^)
    start https://www.python.org/downloads/
    pause
    exit /b 1
)
for /f "tokens=2" %%v in (''python --version 2^>^&1'') do set PYVER=%%v
echo [1/4] Python %PYVER% - OK

echo [2/4] 检查依赖...
python -c "import flask, pandas, numpy, vectorbt, tickflow, apscheduler, requests" >nul 2>&1
if %errorlevel% neq 0 (
    echo       依赖不全，正在安装 ^(首次较慢, 请耐心等待^)...
    python -m pip install -r requirements.txt
    if %errorlevel% neq 0 (
        echo [X] 依赖安装失败，请检查网络后重试
        pause
        exit /b 1
    )
) else (
    echo       依赖已就绪
)

echo [3/4] 检查数据库...
if not exist "a_stock.db" (
    echo [!] 未检测到 a_stock.db，请拷贝数据库文件到本目录
    pause
    exit /b 1
)
echo       a_stock.db - OK

echo [4/4] 启动服务...
echo.
echo   访问地址: http://localhost:5000
echo   停止服务: 在本窗口按 Ctrl+C 或直接关闭窗口
echo ============================================================
echo.

start "" /min cmd /c "timeout /t 8 >nul & start http://localhost:5000"

python app.py

echo.
echo 服务已停止。
pause
