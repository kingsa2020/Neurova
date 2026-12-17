"""进程环境配置读取入口。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)


def get(key: str, default: Optional[str] = None) -> Optional[str]:
    """读取环境变量字符串值，未设置时返回 default。"""
    return os.environ.get(key, default)


def loadEnvFile(envPath: Optional[Path] = None) -> bool:
    """加载 .env 文件进 os.environ；python-dotenv 缺席时返回 False。"""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return False
    return bool(load_dotenv(envPath))


_PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


def clearProxyEnv() -> List[str]:
    """清理继承的代理环境变量（大小写形态），返回实际移除的键名。

    AGENTS.md §0：AI 终端/CI runner 常带 `NO_PROXY=localhost,127.0.0.1,127.0.0.0/8,[::1],::1`，
    httpx 解析不了 CIDR/方括号 IPv6 会抛 `InvalidURL: Invalid port: ':1]'`。
    启动入口在拉起 uvicorn/子进程前统一调用本函数，避免宿主代理写法伪装成本项目故障。
    """
    removed: List[str] = []
    for key in _PROXY_ENV_KEYS:
        for variant in (key, key.lower()):
            if variant in os.environ:
                os.environ.pop(variant, None)
                removed.append(variant)
    return removed


def get_int(key: str, default: int = 0) -> int:
    """读取环境变量并转为整数；缺失或非法时返回 default。"""
    val = os.environ.get(key)
    if val is None:
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def get_bool(key: str, default: bool = False) -> bool:
    """读取环境变量并转为布尔值。"""
    val = os.environ.get(key)
    if val is None:
        return default
    return val.lower() in ("true", "1", "yes", "on")


def proxyUvicornArgs() -> Dict[str, object]:
    """经反代/中继运行时 uvicorn 需要的参数。"""
    return {
        "proxy_headers": True,
        "forwarded_allow_ips": ",".join(
            get_list("NEUROVA_FORWARDED_ALLOW_IPS", default=["127.0.0.1"])
        ),
    }


def get_list(
    key: str,
    default: Optional[List[str]] = None,
    sep: str = ",",
) -> List[str]:
    """读取环境变量并拆分列表，去除空白与空项。"""
    val = os.environ.get(key)
    if val is None:
        return default if default is not None else []
    return [item.strip() for item in val.split(sep) if item.strip()]
