# Docker 部署说明

```bash
cd /opt/ashare-quant
sudo docker compose up -d --build
# 或旧版插件缺失时:
sudo docker-compose up -d --build
```

挂载数据: a_stock.db / auth_config.json / p5_settings.json / reports
