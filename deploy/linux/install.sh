#!/usr/bin/env bash
# 在 Linux 服务器上安装 ashare-quant 运行环境
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

echo "==> 项目目录: $ROOT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: 未找到 python3。请先安装 Python 3.9+"
  exit 1
fi

PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
echo "==> Python: $(python3 --version)"

# 基础系统包 (Debian/Ubuntu)
if command -v apt-get >/dev/null 2>&1; then
  echo "==> 安装系统依赖 (可能需要 sudo)..."
  sudo apt-get update
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    python3-venv python3-pip python3-dev build-essential \
    libsqlite3-dev curl
fi

# 时区提示
if command -v timedatectl >/dev/null 2>&1; then
  TZ_NOW="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
  if [[ -n "${TZ_NOW}" && "${TZ_NOW}" != "Asia/Shanghai" ]]; then
    echo "WARN: 当前时区是 ${TZ_NOW}, 建议设置为 Asia/Shanghai (定时任务按上海时间)"
    echo "      sudo timedatectl set-timezone Asia/Shanghai"
  fi
fi

echo "==> 创建虚拟环境 .venv"
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --upgrade pip setuptools wheel

echo "==> 安装项目与依赖 (含 vectorbt, 可能较久)"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
python -m pip install -e .

echo "==> 校验关键导入"
python - <<'PY'
import ashare_quant
import flask
import pandas
import numpy
import apscheduler
import requests
print("core imports ok:", ashare_quant.__name__)
try:
    import vectorbt
    print("vectorbt ok")
except Exception as e:
    print("WARN: vectorbt import failed:", e)
PY

mkdir -p reports
if [[ ! -f a_stock.db ]]; then
  echo "WARN: 未找到 a_stock.db。请把本地数据库拷到: $ROOT_DIR/a_stock.db"
fi

if [[ ! -f p5_settings.json ]]; then
  cat > p5_settings.json <<'JSON'
{
  "exclude_chinext": false,
  "exclude_star": false,
  "shadow_capital": 10000.0,
  "shadow_max_positions": 2,
  "rebalance_mode": "adaptive",
  "rebalance_weeks": null,
  "adaptive_rebalance_min_weeks": 4,
  "adaptive_rebalance_max_weeks": 6,
  "adaptive_empty_rebalance": false,
  "use_risk_sizing": false,
  "risk_per_trade_R": 0.02,
  "max_R": 0.02,
  "position_fraction": 0.9,
  "max_gross_exposure": 0.9,
  "min_cash_buffer": 0.1,
  "daily_loss_stop": 0.03,
  "market_exit": true,
  "market_ma_window": 60,
  "theme_cap_force_one": true,
  "theme_track": false,
  "skip_top_n": 10,
  "min_avg_amount": 15000000.0,
  "small_account_min_avg_amount": 8000000.0,
  "reject_if_cost_edge_fail": false,
  "combo_profile": "B2_eq90_mexit_1m"
}
JSON
  echo "==> 已写入默认 p5_settings.json"
fi

echo
echo "安装完成。"
echo "下一步:"
echo "  1) 确认 a_stock.db 已就位"
echo "  2) sudo bash deploy/linux/install-service.sh"
echo "  3) 浏览器访问 http://服务器IP:5000"
