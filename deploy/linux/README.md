# A股量化系统 - Linux 部署说明
#
# 适用场景: 个人/小团队在 Linux 服务器上跑 Web 界面、定时更新、影子盘
# 推荐: Ubuntu 22.04 / Debian 12 / 同类 x86_64
# 不依赖 Docker (vectorbt/numba 在容器里也行, 但本方案更直接)

## 0. 你需要准备

1. 一台 Linux 服务器, 能 SSH 登录
2. 本机已有可用的 `a_stock.db` (约 2~3GB, 不在 git 里)
3. 可选: `ai_config.json`、`tickflow_key.txt`、自定义 `p5_settings.json`
4. 开放端口: 默认 `5000` (或前面挂 Nginx 用 `80/443`)

## 1. 一键从 Windows 推到服务器 (推荐)

在项目根目录 PowerShell:

```powershell
# 首次: 只装代码与依赖, 不同步大数据库
.\scripts\deploy-to-linux.ps1 -Server user@your.server.ip -RemoteDir /opt/ashare-quant

# 同步数据库 (首次或本地 DB 更新后)
.\scripts\deploy-to-linux.ps1 -Server user@your.server.ip -RemoteDir /opt/ashare-quant -SyncDb

# 安装/刷新 systemd 服务并启动
.\scripts\deploy-to-linux.ps1 -Server user@your.server.ip -RemoteDir /opt/ashare-quant -InstallService -Start
```

需要本机有 `scp`/`ssh` (Windows 10+ 自带 OpenSSH 客户端)。

## 2. 服务器上手动安装

```bash
# 上传代码后在服务器执行
cd /opt/ashare-quant
bash deploy/linux/install.sh

# 把 a_stock.db 放到项目根 (或 ASHARE_QUANT_DB 指定路径)
# 启动
sudo systemctl enable --now ashare-quant
sudo systemctl status ashare-quant
```

浏览器访问: `http://服务器IP:5000`

## 3. 环境变量

`deploy/linux/ashare-quant.env.example` 复制为 `/etc/ashare-quant.env` 后按需改:

| 变量 | 含义 | 默认 |
|---|---|---|
| `ASHARE_QUANT_ROOT` | 项目根 | `/opt/ashare-quant` |
| `ASHARE_QUANT_DB` | 数据库路径 | `$ROOT/a_stock.db` |
| `ASHARE_QUANT_REPORTS` | 报告目录 | `$ROOT/reports` |
| `ASHARE_QUANT_P5_SETTINGS` | P5 配置 | `$ROOT/p5_settings.json` |
| `ASHARE_QUANT_AI_CONFIG` | AI 配置 | `$ROOT/ai_config.json` |
| `ASHARE_QUANT_HOST` | 监听地址 | `0.0.0.0` |
| `ASHARE_QUANT_PORT` | 端口 | `5000` |

## 4. 日常运维

```bash
sudo systemctl restart ashare-quant
sudo journalctl -u ashare-quant -f
cd /opt/ashare-quant && source .venv/bin/activate
python -m ashare_quant update-db
python -m ashare_quant --help
```

## 5. 可选: Nginx 反代

见 `deploy/linux/nginx-ashare-quant.conf`。适合绑定域名、HTTPS、隐藏 5000 端口。

## 6. 注意

- `a_stock.db` 很大, 首次建议 `rsync`/`scp` 单独传, 别塞进 git
- 系统时区建议 `Asia/Shanghai` (定时 15:10 更新按上海时间)
- 当前用 Flask 内置服务器 + systemd 单进程, 足够本系统单用户使用
- 依赖含 `vectorbt`/`numba`, 安装可能较久; 服务器内存建议 >= 4GB
- 安全: 不要把未鉴权 Web 裸奔到公网; 至少防火墙只放行自己 IP, 或上 Nginx 基础认证/VPN


