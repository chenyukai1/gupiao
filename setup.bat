@echo off
chcp 65001 >nul 2>&1
title A股量化数据项目 - 环境安装

echo ============================================================
echo   A股量化数据项目 - 新电脑环境安装
echo ============================================================
echo.

:: ── 检查 Python ──
echo [1/4] 检查 Python 环境...
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo.
    echo   未检测到 Python!
    echo.
    echo   请先安装 Python 3.9+:
    echo     下载地址: https://www.python.org/downloads/
    echo.
    echo   安装时务必勾选 "Add Python to PATH" !!!
    echo.
    echo   安装完成后，重新运行此脚本。
    echo.
    start https://www.python.org/downloads/
    pause
    exit /b 1
)
for /f "tokens=2" %%v in ('python --version 2^>^&1') do set PYVER=%%v
echo   Python %PYVER% - OK
echo.

:: ── 检查 pip ──
echo [2/4] 检查 pip...
python -m pip --version >nul 2>&1
if %errorlevel% neq 0 (
    echo   未检测到 pip，正在安装...
    python -m ensurepip --upgrade
)
echo   pip - OK
echo.

:: ── 安装依赖 ──
echo [3/4] 安装 Python 依赖包...
echo   baostock  - K线数据 (baostock.com)
echo   akshare   - 基本面数据 (东方财富)
echo   openpyxl  - Excel 报告生成
echo   tqdm      - 进度条
echo.
python -m pip install -r requirements.txt --quiet
if %errorlevel% neq 0 (
    echo.
    echo   部分包安装失败，尝试逐个安装...
    python -m pip install baostock
    python -m pip install akshare
    python -m pip install openpyxl
    python -m pip install tqdm
)
echo.
echo   依赖安装完成!
echo.

:: ── 验证安装 ──
echo [4/4] 验证安装...
python -c "import baostock; print(f'  baostock {baostock.__version__} - OK')"
python -c "import akshare; print(f'  akshare  {akshare.__version__} - OK')"
python -c "import openpyxl; print(f'  openpyxl {openpyxl.__version__} - OK')"
python -c "import tqdm; print(f'  tqdm     {tqdm.__version__} - OK')"
echo.

:: ── 检查数据库 ──
echo ============================================================
if exist "a_stock.db" (
    echo   数据库 a_stock.db 已存在
    echo   运行 python update_db.py 即可增量更新
) else (
    echo   未检测到数据库 a_stock.db
    echo.
    echo   请从旧电脑拷贝以下文件到新电脑同一目录:
    echo     a_stock.db  (约 1.9 GB)
    echo.
    echo   如果没有数据库文件，运行以下命令初始化:
    echo     python fetch_all_stocks.py        # K线数据 (~2小时)
    echo     python fetch_fundamentals_ak.py   # 基本面 (~10分钟)
)
echo ============================================================
echo.
echo 安装完成! 常用命令:
echo.
echo   python update_db.py              日常更新 (K线+基本面)
echo   python update_db.py --status     查看数据库状态
echo   python td9_deep_filter.py        神奇九转筛选
echo.
pause
