#!/usr/bin/env bash
# 安装 systemd 服务
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
UNIT_SRC="$ROOT_DIR/deploy/linux/ashare-quant.service"
ENV_SRC="$ROOT_DIR/deploy/linux/ashare-quant.env.example"
UNIT_DST="/etc/systemd/system/ashare-quant.service"
ENV_DST="/etc/ashare-quant.env"
APP_USER="${SUDO_USER:-${USER}}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请用 sudo 运行: sudo bash deploy/linux/install-service.sh"
  exit 1
fi

if [[ ! -x "$ROOT_DIR/.venv/bin/python" ]]; then
  echo "ERROR: 未找到 $ROOT_DIR/.venv/bin/python, 请先运行 bash deploy/linux/install.sh"
  exit 1
fi

if [[ ! -f "$ENV_DST" ]]; then
  sed "s#/opt/ashare-quant#${ROOT_DIR}#g" "$ENV_SRC" > "$ENV_DST"
  chmod 644 "$ENV_DST"
  echo "==> 已写入 $ENV_DST"
fi

# 生成 unit, 替换路径与用户
tmp_unit="$(mktemp)"
sed \
  -e "s#/opt/ashare-quant#${ROOT_DIR}#g" \
  -e "s#User=ashare#User=${APP_USER}#g" \
  -e "s#Group=ashare#Group=${APP_USER}#g" \
  "$UNIT_SRC" > "$tmp_unit"
install -m 644 "$tmp_unit" "$UNIT_DST"
rm -f "$tmp_unit"

systemctl daemon-reload
systemctl enable ashare-quant
echo "==> 已安装并 enable ashare-quant"
echo "启动: systemctl start ashare-quant"
echo "状态: systemctl status ashare-quant"
echo "日志: journalctl -u ashare-quant -f"
