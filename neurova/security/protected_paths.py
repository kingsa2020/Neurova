# -*- coding: utf-8 -*-
"""数据根与执行配置的受保护路径边界（M-08 单一事实源）。

文件工具对绝对路径不设限时，数据根下的 `.jwt_secret`（JWT 签名密钥）、
`users.db`（用户库）、`hooks.json`（hooks 执行面）与 `agent/`（各 agent
私有数据/工作区）都可被任意读写；在工作区写 `hooks.json` 还能形成重启后
以 shell=True 执行的持久化链。

本模块只回答两个问题，供 `FilePathGuardian` 与文件工具共用同一口径：
- 路径是否落在受保护数据根/敏感配置内；
- 路径是否是 hooks 配置（写/删/改名一律拒绝，配置面不可由工具修改）。
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import List, Optional

from neurova.core.data_root import get_data_root
from neurova.core.logger import get_logger
from neurova.core.safe_paths import isPathWithin

logger = get_logger(__name__)

_SENSITIVE_NAMES = frozenset({
    ".jwt_secret",
    "users.db",
    "users.db-wal",
    "users.db-shm",
    "hooks.json",
})


def _isUnder(path: str, protected: str) -> bool:
    """兼容旧调用名：边界判据单源委托 ``core.safe_paths.isPathWithin``。"""
    return isPathWithin(path, protected)


@functools.lru_cache(maxsize=32)
def _protectedDataPathsCached(dataRootEnv: str, hooksEnv: str) -> tuple:
    paths: List[str] = []
    try:
        root = get_data_root()
        resolved = root.resolve()
        paths.extend([
            str(root),
            str(resolved),
            str(resolved / "agents"),
            str(resolved / "agent"),
            str(resolved / ".jwt_secret"),
            str(resolved / "users.db"),
            str(resolved / "hooks.json"),
        ])
    except Exception as exc:  # noqa: BLE001 - 数据根不可解析时按无额外保护根处理
        logger.debug("数据根保护路径解析失败（按无额外保护根处理）: %s", exc)
    if hooksEnv:
        try:
            expanded = Path(hooksEnv).expanduser()
            paths.extend([str(expanded), str(expanded.resolve())])
        except Exception:  # noqa: BLE001
            paths.append(hooksEnv)
    return tuple(dict.fromkeys(paths))


def protectedDataPaths() -> List[str]:
    """当前数据根与 hooks 配置的受保护路径清单（按 env 键缓存，调用期失效）。

    路径扫描一次会反复调用本函数；每次重新 resolve/拼装是纯重复开销。
    缓存键取 env 原文，NEUROVA_DATA_DIR / NEUROVA_HOOKS_CONFIG 变化自然换键。
    """
    dataRootEnv = str(os.environ.get("NEUROVA_DATA_DIR") or "")
    hooksEnv = str(os.environ.get("NEUROVA_HOOKS_CONFIG") or "").strip()
    return list(_protectedDataPathsCached(dataRootEnv, hooksEnv))


def isWorkspaceExemptPath(path: str, protected_root: str, workspace_root: str) -> bool:
    """路径落在受保护根内但属于 agent 自身工作区时返回 True。

    仅当工作区是受保护根的**严格子目录**（生产为
    `data/agent/<属主>/<agent>/workspaces`）时生效；工作区等于/包含受保护根
    一律不放宽。路径按解析后的真实路径比较，工作区内指向外部的符号链接
    不会被豁免。
    """
    if not path or not protected_root or not workspace_root:
        return False
    try:
        workspace = Path(workspace_root).resolve()
        root = Path(protected_root).resolve()
        candidate = Path(path).resolve()
    except Exception:  # noqa: BLE001 - 解析失败按不受豁免处理（fail-closed）
        return False
    if workspace == root or not _isUnder(str(workspace), str(root)):
        return False
    return _isUnder(str(candidate), str(workspace))


def protectedDataPathReason(path: str, *, workspace_root: str = "") -> Optional[str]:
    """路径命中受保护面时返回原因标签；空值/普通路径返回 None。

    判定看展开/绝对化后的路径与拿到的原串，且对敏感文件按 basename 兜底
    （防 `data/../data/.jwt_secret` 这类别名写法与外部散落的同名配置文件）。
    `workspace_root` 传入 agent 自身工作区根时，工作区内路径不再因落在
    数据根下被拒（凭据文件名与其他受保护根仍照常拒绝）。
    """
    if not path:
        return None
    raw = str(path)
    expanded = os.path.expanduser(raw)
    candidates = [raw, expanded]
    try:
        candidates.append(os.path.abspath(expanded))
    except Exception as exc:  # noqa: BLE001
        logger.debug("路径绝对化失败（保留原串候选）: %s", exc)
    baseName = os.path.basename(raw.replace("\\", "/").rstrip("/")).lower()
    if baseName in _SENSITIVE_NAMES:
        return baseName
    for candidate in candidates:
        try:
            resolved = str(Path(candidate).resolve())
        except Exception:  # noqa: BLE001
            resolved = ""
        for probe in (candidate, resolved):
            for root in protectedDataPaths():
                if not _isUnder(probe, root):
                    continue
                if workspace_root and isWorkspaceExemptPath(
                    resolved or probe, root, workspace_root
                ):
                    continue
                return root
    return None


def isHooksConfigPath(path: str) -> bool:
    """是否为 hooks 配置文件名（写/删/改名一律拒绝，不依赖所在目录）。"""
    if not path:
        return False
    return os.path.basename(str(path).replace("\\", "/").rstrip("/")).lower() == "hooks.json"
