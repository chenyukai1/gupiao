"""Web 登录鉴权：会话 + 本地账号配置。"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Mapping, Optional, Tuple

from werkzeug.security import check_password_hash

from ashare_quant.config.paths import PATHS, PROJECT_ROOT
from ashare_quant.config.settings import load_json_settings

DEFAULT_USERNAME = "admin"
DEFAULT_PASSWORD = "admin123"
SESSION_USER_KEY = "auth_user"


def _truthy(value: Optional[str]) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def resolve_secret_key(
    environ: Optional[Mapping[str, str]] = None,
    project_root: Optional[Path] = None,
) -> str:
    """优先环境变量，否则读写项目根下的 .web_secret_key。"""

    env = os.environ if environ is None else environ
    configured = (env.get("ASHARE_QUANT_SECRET_KEY") or "").strip()
    if configured:
        return configured

    root = Path(project_root or PROJECT_ROOT)
    secret_path = root / ".web_secret_key"
    if secret_path.exists():
        existing = secret_path.read_text(encoding="utf-8").strip()
        if existing:
            return existing

    generated = secrets.token_hex(32)
    try:
        secret_path.write_text(generated + "\n", encoding="utf-8")
        try:
            os.chmod(secret_path, 0o600)
        except OSError:
            pass
    except OSError:
        # 写不进去时退回进程内密钥（重启会失效会话）
        return generated
    return generated


def load_auth_credentials(
    environ: Optional[Mapping[str, str]] = None,
    config_path: Optional[Path] = None,
) -> Tuple[str, Optional[str], Optional[str], bool]:
    """返回 (username, plain_password, password_hash, using_default).

    优先级：
    1. 环境变量 ASHARE_QUANT_AUTH_USER / ASHARE_QUANT_AUTH_PASSWORD
    2. auth_config.json 的 username + password 或 password_hash
    3. 默认 admin / admin123
    """

    env = os.environ if environ is None else environ
    path = Path(config_path or PATHS.auth_config)
    file_cfg = load_json_settings(path, defaults={}) if path.exists() else {}

    username = (
        (env.get("ASHARE_QUANT_AUTH_USER") or "").strip()
        or str(file_cfg.get("username") or "").strip()
        or DEFAULT_USERNAME
    )
    env_password = env.get("ASHARE_QUANT_AUTH_PASSWORD")
    if env_password is not None and str(env_password) != "":
        return username, str(env_password), None, False

    plain = file_cfg.get("password")
    hashed = file_cfg.get("password_hash")
    if plain is not None and str(plain) != "":
        return username, str(plain), None, False
    if hashed is not None and str(hashed) != "":
        return username, None, str(hashed), False

    return username, DEFAULT_PASSWORD, None, True


def verify_password(plain_or_none: Optional[str], password_hash: Optional[str], candidate: str) -> bool:
    if plain_or_none is not None:
        return secrets.compare_digest(str(plain_or_none), str(candidate))
    if password_hash:
        try:
            return check_password_hash(password_hash, candidate)
        except (ValueError, TypeError):
            return False
    return False


def is_auth_disabled(environ: Optional[Mapping[str, str]] = None) -> bool:
    env = os.environ if environ is None else environ
    return _truthy(env.get("ASHARE_QUANT_AUTH_DISABLED"))


def public_endpoints() -> frozenset:
    return frozenset(
        {
            "static",
            "auth.login",
            "auth.logout",
            "auth.me",
        }
    )
