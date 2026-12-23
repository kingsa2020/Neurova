# -*- coding: utf-8 -*-
"""Docker 沙箱 argv 单源（Core F-32）。

`code_sandbox` / `container_sandbox` / `execution_layers.DockerExecutor` 三条容器
执行路径共用本模块生成 `docker run` 参数；安全基线（断网、只读根、非特权用户、
禁提权、资源上限）只维护这一份，不再各自分叉。
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence

DOCKER_MEMORY_LIMIT = "512m"
DOCKER_CPU_LIMIT = "1"
DOCKER_PIDS_LIMIT = "64"
DOCKER_TMPFS_SPEC = "/tmp:rw,noexec,nosuid,size=64m"


def buildDockerRunArgv(
    image: str,
    commandArgv: Sequence[str],
    *,
    name: Optional[str] = None,
    workspace: Optional[str] = None,
    workdir: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
    memory: str = DOCKER_MEMORY_LIMIT,
    cpus: str = DOCKER_CPU_LIMIT,
    pidsLimit: str = DOCKER_PIDS_LIMIT,
    tmpfsSpec: str = DOCKER_TMPFS_SPEC,
    extraArgs: Optional[Sequence[str]] = None,
) -> List[str]:
    """构造统一的 `docker run --rm` 安全基线 argv。"""
    argv: List[str] = ["docker", "run", "--rm"]
    if name:
        argv.extend(["--name", str(name)])
    argv.extend([
        "--network", "none",
        "--read-only",
        "--tmpfs", tmpfsSpec,
        "--memory", memory,
        "--cpus", cpus,
        "--pids-limit", str(pidsLimit),
        "--user", "nobody",
        "--security-opt", "no-new-privileges",
        "--cap-drop", "ALL",
    ])
    if workspace:
        argv.extend(["-v", f"{workspace}:/work:ro"])
    if workdir:
        argv.extend(["-w", str(workdir)])
    for key, value in (env or {}).items():
        argv.extend(["-e", f"{key}={value}"])
    if extraArgs:
        argv.extend(str(item) for item in extraArgs)
    argv.append(str(image))
    argv.extend(str(item) for item in commandArgv)
    return argv


__all__ = [
    "DOCKER_MEMORY_LIMIT",
    "DOCKER_CPU_LIMIT",
    "DOCKER_PIDS_LIMIT",
    "DOCKER_TMPFS_SPEC",
    "buildDockerRunArgv",
]
