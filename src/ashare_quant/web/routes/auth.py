"""登录 / 登出路由。"""

from __future__ import annotations

import secrets
from urllib.parse import urlparse

from flask import (
    Blueprint,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from ashare_quant.web.auth import SESSION_USER_KEY, load_auth_credentials, verify_password

bp = Blueprint("auth", __name__)


def _safe_next_url(raw: str) -> str:
    if not raw:
        return "/"
    parsed = urlparse(raw)
    if parsed.scheme or parsed.netloc:
        return "/"
    if not raw.startswith("/"):
        return "/"
    return raw


@bp.route("/login", methods=["GET", "POST"])
def login():
    if not current_app.config.get("AUTH_ENABLED", True):
        return redirect("/")

    if session.get(SESSION_USER_KEY):
        return redirect(_safe_next_url(request.args.get("next") or "/"))

    error = None
    next_url = _safe_next_url(request.args.get("next") or request.form.get("next") or "/")
    expected_user, plain, hashed, _ = load_auth_credentials()
    form_username = expected_user

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        form_username = username or expected_user
        user_ok = secrets.compare_digest(username, expected_user)
        pass_ok = verify_password(plain, hashed, password)
        if user_ok and pass_ok:
            session.clear()
            session[SESSION_USER_KEY] = expected_user
            session.permanent = True
            return redirect(next_url)
        error = "用户名或密码错误"

    return render_template(
        "login.html",
        error=error,
        next_url=next_url,
        default_hint=bool(current_app.config.get("AUTH_USING_DEFAULT")),
        username_value=form_username,
    )


@bp.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/api/me")
def me():
    if not current_app.config.get("AUTH_ENABLED", True):
        return jsonify({"authenticated": True, "auth_enabled": False, "user": "anonymous"})
    user = session.get(SESSION_USER_KEY)
    return jsonify(
        {
            "authenticated": bool(user),
            "auth_enabled": True,
            "user": user,
        }
    )
