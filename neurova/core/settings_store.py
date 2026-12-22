# -*- coding: utf-8 -*-
"""设置文件持久层单源（§4.3 重复实现家族收口）。

各域 settings 模块此前各自重复：环境变量覆盖路径解析、JSON 读取容错、
tmp+os.replace 原子写入。这里收口这三件事；域模块只保留 DEFAULTS/schema、
校验与优先级（env > 文件 > 默认）语义。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from neurova.core.atomic_io import saveJsonStore
from neurova.core.data_root import resolveDataPath
from neurova.core.logger import get_logger

logger = get_logger(__name__)


def settingsFilePath(
    envKey: str, filename: str, path: Optional[Path] = None
) -> Path:
    """设置文件落点：显式 path > env 覆盖 > 数据根下 filename。"""
    if path:
        return Path(path)
    custom = (os.environ.get(envKey) or "").strip()
    if custom:
        return Path(custom)
    return resolveDataPath(filename)


def readSettingsFile(path: Path) -> Optional[Dict[str, Any]]:
    """读取 JSON 对象；缺失/损坏/非对象返回 None（调用方回退同一份 DEFAULTS）。"""
    target = Path(path)
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - 配置损坏回退默认，不阻断业务
        logger.warning("设置文件读取失败 %s: %s", target, exc)
        return None
    if not isinstance(data, dict):
        logger.warning("设置文件顶层不是对象 %s", target)
        return None
    return data


def saveSettingsFile(path: Path, data: Dict[str, Any]) -> bool:
    """原子落盘（复用 core.atomic_io）；IO 失败返回 False 并留日志。"""
    try:
        saveJsonStore(path, data)
        return True
    except Exception as exc:  # noqa: BLE001 - 与各域既有 save_settings 返回契约一致
        logger.error("设置文件写入失败 %s: %s", path, exc)
        return False
