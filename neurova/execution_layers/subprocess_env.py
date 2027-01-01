# -*- coding: utf-8 -*-
"""子进程环境隔离（AS-5）——白名单继承 + 敏感键剥离 + 显式注入通道。

`LocalExecutor._run` 不再把完整宿主 `os.environ` 合并进子进程：
- 仅继承系统运行必需键（PATH/USERPROFILE/TEMP/...）；
- 一律剥离 `NEUROVA_*` 与 `*_API_KEY`/`*_TOKEN`/`*_SECRET`/`*_PASSWORD`
  等凭据键（大小写不敏感）；
- 调用方显式传入的 `env` 作为可信注入通道原样合并（供工具/测试按需注入）。
"""
from __future__ import annotations

import os
from typing import Any, Dict, Mapping, Optional

__all__ = [
    "ENV_ALLOWLIST",
    "isSensitiveEnvKey",
    "buildSubprocessEnv",
]

ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "OS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "NUMBER_OF_PROCESSORS",
        "USERNAME",
        "USERDOMAIN",
        "COMPUTERNAME",
        "HOSTNAME",
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TZ",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XAUTHORITY",
        "SHELL",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "PYTHONIOENCODING",
        "PYTHONUTF8",
        "PYTHONPATH",
        "PWD",
        "OLDPWD",
    }
)

_SENSITIVE_FRAGMENTS = (
    "API_KEY",
    "APIKEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "ACCESS_KEY",
    "PRIVATE_KEY",
    "CREDENTIAL",
    "AUTH",
)


def isSensitiveEnvKey(key: Any) -> bool:
    """是否敏感环境键：`NEUROVA_*` 与常见凭据/密钥/口令命名。"""
    name = str(key or "").strip().upper()
    if not name:
        return True
    if name.startswith("NEUROVA_"):
        return True
    return any(fragment in name for fragment in _SENSITIVE_FRAGMENTS)


def buildSubprocessEnv(
    baseEnv: Optional[Mapping[str, Any]] = None,
    overrides: Optional[Mapping[str, Any]] = None,
) -> Dict[str, str]:
    """构建子进程环境：白名单继承宿主必需键，敏感键不继承；显式 overrides 优先。"""
    source = os.environ if baseEnv is None else baseEnv
    env: Dict[str, str] = {}
    for key, value in source.items():
        if value is None:
            continue
        name = str(key)
        upper = name.upper()
        if upper not in ENV_ALLOWLIST:
            continue
        if isSensitiveEnvKey(name):
            continue
        env[name] = str(value)
    for key, value in (overrides or {}).items():
        if value is None:
            continue
        env[str(key)] = str(value)
    return env
