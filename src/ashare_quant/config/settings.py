"""JSON 用户配置的安全读写。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Mapping, Optional


def load_json_settings(
    path: Path, defaults: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    """读取 JSON 对象；文件不存在时返回默认值，格式错误时抛出明确异常。"""

    result = dict(defaults or {})
    source = Path(path)
    if not source.exists():
        return result
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取配置文件 {source}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"配置文件必须是 JSON 对象: {source}")
    result.update(payload)
    return result


def save_json_settings(path: Path, settings: Mapping[str, Any]) -> None:
    """在同目录写临时文件后原子替换，避免中断时留下半个 JSON。"""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(dict(settings), handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise

