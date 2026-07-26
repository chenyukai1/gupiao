"""Flask 应用工厂和生产启动入口。"""

from __future__ import annotations

import os
import threading
from datetime import timedelta
from typing import Mapping, Optional

from flask import Flask, jsonify, redirect, request, session, url_for

from ashare_quant.config.paths import DB_PATH
from ashare_quant.web.auth import (
    SESSION_USER_KEY,
    is_auth_disabled,
    load_auth_credentials,
    public_endpoints,
    resolve_secret_key,
)
from ashare_quant.web.routes.auth import bp as auth_blueprint
from ashare_quant.web.routes.backtests import bp as backtests_blueprint
from ashare_quant.web.routes.operations import bp as operations_blueprint
from ashare_quant.web.routes.portfolios import bp as portfolios_blueprint
from ashare_quant.web.routes.positions import bp as positions_blueprint
from ashare_quant.web.routes.scans import bp as scans_blueprint
from ashare_quant.web.services.screening import screen_data
from ashare_quant.web.services.updates import setup_scheduler


def create_app(config: Optional[Mapping[str, object]] = None) -> Flask:
    """创建无启动副作用的 Flask 应用，便于测试和 WSGI 部署。"""

    app = Flask(__name__, template_folder="templates", static_folder="static")
    username, _, _, using_default = load_auth_credentials()
    auth_enabled = not is_auth_disabled()

    app.config.from_mapping(
        DATABASE=DB_PATH,
        START_BACKGROUND_TASKS=False,
        SECRET_KEY=resolve_secret_key(),
        AUTH_ENABLED=auth_enabled,
        AUTH_USING_DEFAULT=using_default and auth_enabled,
        AUTH_USERNAME=username,
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    app.json.ensure_ascii = False
    if config:
        app.config.update(config)

    # 单元测试默认关闭登录门槛，除非显式打开 AUTH_ENABLED
    if app.config.get("TESTING") and (not config or "AUTH_ENABLED" not in config):
        app.config["AUTH_ENABLED"] = False

    app.register_blueprint(auth_blueprint)
    app.register_blueprint(scans_blueprint)
    app.register_blueprint(positions_blueprint)
    app.register_blueprint(portfolios_blueprint)
    app.register_blueprint(operations_blueprint)
    app.register_blueprint(backtests_blueprint)

    @app.before_request
    def _require_login():
        if not app.config.get("AUTH_ENABLED", True):
            return None
        endpoint = request.endpoint
        if endpoint in public_endpoints():
            return None
        if request.path.startswith("/static/"):
            return None
        if session.get(SESSION_USER_KEY):
            return None
        if request.path.startswith("/api/"):
            return jsonify({"error": "未登录", "login_required": True}), 401
        nxt = request.path
        if request.query_string:
            nxt = f"{request.path}?{request.query_string.decode()}"
        return redirect(url_for("auth.login", next=nxt))

    return app


app = create_app()


def main() -> None:
    host = os.environ.get("ASHARE_QUANT_HOST", "0.0.0.0")
    port = int(os.environ.get("ASHARE_QUANT_PORT", "5000"))

    print("=" * 60)
    print("  A股多策略选股系统 - Web UI")
    print("=" * 60)
    print(f"  数据库: {DB_PATH}")
    print(f"  监听: {host}:{port}")
    if app.config.get("AUTH_ENABLED", True):
        user = app.config.get("AUTH_USERNAME", "admin")
        print(f"  登录保护: 已开启 (用户 {user})")
        if app.config.get("AUTH_USING_DEFAULT"):
            print("  警告: 正在使用默认密码 admin/admin123")
            print("        请复制 auth_config.example.json 为 auth_config.json 并修改密码")
            print("        或设置环境变量 ASHARE_QUANT_AUTH_USER / ASHARE_QUANT_AUTH_PASSWORD")
    else:
        print("  登录保护: 已关闭 (ASHARE_QUANT_AUTH_DISABLED)")
    print("  正在后台加载数据, 请稍候...")
    print()
    print(f"  打开浏览器访问: http://localhost:{port}")
    print("=" * 60)

    setup_scheduler()
    threading.Thread(target=screen_data, daemon=True).start()
    app.run(host=host, port=port, debug=False)


if __name__ == "__main__":
    main()

