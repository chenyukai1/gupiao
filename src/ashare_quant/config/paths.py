"""集中解析项目运行路径。

默认保持历史布局；部署或测试可通过 ``ASHARE_QUANT_*`` 环境变量覆盖。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional


_REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class ProjectPaths:
    """系统所有可写运行路径的不可变快照。"""

    project_root: Path
    database: Path
    reports: Path
    p5_settings: Path
    ai_config: Path
    auth_config: Path


def _resolve_path(raw: str, root: Path) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def resolve_paths(environ: Optional[Mapping[str, str]] = None) -> ProjectPaths:
    """根据环境变量解析运行路径，不创建文件或目录。"""

    env = os.environ if environ is None else environ
    root = _resolve_path(env.get("ASHARE_QUANT_ROOT", str(_REPOSITORY_ROOT)), _REPOSITORY_ROOT)
    return ProjectPaths(
        project_root=root,
        database=_resolve_path(env.get("ASHARE_QUANT_DB", "a_stock.db"), root),
        reports=_resolve_path(env.get("ASHARE_QUANT_REPORTS", "reports"), root),
        p5_settings=_resolve_path(
            env.get("ASHARE_QUANT_P5_SETTINGS", "p5_settings.json"), root
        ),
        ai_config=_resolve_path(env.get("ASHARE_QUANT_AI_CONFIG", "ai_config.json"), root),
        auth_config=_resolve_path(
            env.get("ASHARE_QUANT_AUTH_CONFIG", "auth_config.json"), root
        ),
    )


def ensure_runtime_directories(paths: ProjectPaths = None) -> None:
    """只创建系统明确拥有的输出目录。"""

    active = PATHS if paths is None else paths
    active.reports.mkdir(parents=True, exist_ok=True)
    active.database.parent.mkdir(parents=True, exist_ok=True)
    active.p5_settings.parent.mkdir(parents=True, exist_ok=True)


PATHS = resolve_paths()

# 迁移期为旧模块提供字符串常量。
PROJECT_ROOT = str(PATHS.project_root)
DB_PATH = str(PATHS.database)
REPORTS_DIR = str(PATHS.reports)
P5_SETTINGS_PATH = str(PATHS.p5_settings)
AI_CONFIG_PATH = str(PATHS.ai_config)
AUTH_CONFIG_PATH = str(PATHS.auth_config)
