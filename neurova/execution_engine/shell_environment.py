# -*- coding: utf-8 -*-
"""Agent shell 的执行环境单源：工作目录 + 项目 .venv PATH。

为什么单独成模块：`computer_shell`（LocalExecutor.execShell）与 `exec_command`
（shell_sessions）是两条起进程的路径，但同属"agent 在用户机器上跑 shell"。
工作区 cwd 与项目解释器 PATH 若各写一份，就会出现一条对、一条错的漂移
（2026-12-14 面板：computer_shell 相对路径按后端 cwd 解析、PATH 的 python 缺
feedparser，而 run_code 用项目 venv 正常）。
"""

import os
import sys
from pathlib import Path
from typing import Mapping, Optional

from neurova.execution_layers.subprocess_env import buildSubprocessEnv


def projectVenvScriptsDir() -> str:
    """项目 `.venv` 的解释器目录（Windows=Scripts，POSIX=bin；不存在返回空串）。"""
    names = ("Scripts", "bin") if os.name == "nt" else ("bin", "Scripts")
    candidates = []
    prefix = str(getattr(sys, "prefix", "") or "")
    if prefix:
        candidates.extend(Path(prefix) / name for name in names)
    repoRoot = Path(__file__).resolve().parents[2]
    candidates.extend(repoRoot / ".venv" / name for name in names)
    for candidate in candidates:
        if candidate.is_dir():
            return str(candidate)
    return ""


def _pathKey(env: Mapping[str, str]) -> str:
    for key in env:
        if key.upper() == "PATH":
            return key
    return "PATH"


def shellEnvWithProjectVenv(
    baseEnv: Optional[Mapping[str, str]] = None,
) -> dict:
    """白名单复制环境并把项目 .venv 解释器目录前置到 PATH（已在前则不重复）。

    AS-5：先经 `buildSubprocessEnv` 剥离宿主凭据与 `NEUROVA_*`，避免这条
    显式 env 通道把完整 os.environ 又带回子进程。
    """
    env = buildSubprocessEnv(baseEnv if baseEnv is not None else os.environ)
    scriptsDir = projectVenvScriptsDir()
    if not scriptsDir:
        return env
    pathKey = _pathKey(env)
    existing = [part for part in str(env.get(pathKey, "")).split(os.pathsep) if part]
    if scriptsDir.lower() not in {part.lower() for part in existing}:
        existing.insert(0, scriptsDir)
    env[pathKey] = os.pathsep.join(existing)
    return env


def resolveShellWorkdir(workspace: str, requested: Optional[str]) -> Optional[str]:
    """shell 启动目录：缺省=agent 工作区；相对 workdir 锚定工作区。

    工作区必须是**真实目录**才作 cwd（与 `sandbox_root.resolveWorkspaceRoot`
    同口径）：`workspace_path` 是替身/已删目录/畸形串时若原样下传，子进程启动
    会抛 `WinError 267 目录名称无效`——看起来像 shell 坏了，其实是夹具/失配的
    伪路径被当成了真工作区。
    """
    workspaceText = str(workspace or "").strip()
    if workspaceText and not os.path.isdir(workspaceText):
        workspaceText = ""
    requestedText = str(requested or "").strip()
    if requestedText:
        if not os.path.isabs(requestedText) and workspaceText:
            return os.path.join(workspaceText, requestedText)
        return requestedText
    return workspaceText or None
