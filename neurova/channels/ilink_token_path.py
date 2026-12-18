# -*- coding: utf-8 -*-
"""iLink token 文件路径单源校验（F-47）。

`wechat` iLink 的 `extra.token_file` 允许配置本机路径：只允许落在**数据根**或
历史默认命名空间 `~/.Neurova/` 之内（默认 `~/.Neurova/weixin_bot_token`）。
越界路径（含 `..` 逃逸、指向外部的符号链接）显式 `ValueError`，不静默读写；
token 读取故障（权限/目录等）也须显式上抛，不折成「未登录」。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

#: 默认 token 落点（历史默认命名空间，单源）
ILINK_DEFAULT_TOKEN_FILE = "~/.Neurova/weixin_bot_token"


def _allowedRoots() -> list[Path]:
    from neurova.core.data_root import get_data_root

    roots = [get_data_root().resolve()]
    try:
        roots.append((Path.home() / ".Neurova").resolve())
    except Exception:  # noqa: BLE001 - 无 home 环境时只剩数据根
        pass
    return roots


def resolveIlinkTokenPath(raw: Optional[str] = None) -> Path:
    """解析并校验 iLink token 文件路径（返回已 resolve 的绝对路径）。

    允许根：数据根（`get_data_root()`）与 `~/.Neurova/`；路径必须严格位于
    某个允许根内（不能等于根目录本身）。越界抛 ValueError。
    """
    candidate = str(raw or "").strip() or ILINK_DEFAULT_TOKEN_FILE
    try:
        resolved = Path(candidate).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"iLink token 文件路径无效: {candidate!r}") from exc
    for root in _allowedRoots():
        if resolved != root and resolved.is_relative_to(root):
            return resolved
    raise ValueError(
        f"iLink token 文件路径越界: {candidate!r}（仅允许数据根或 ~/.Neurova 内）"
    )


__all__ = ["ILINK_DEFAULT_TOKEN_FILE", "resolveIlinkTokenPath"]
