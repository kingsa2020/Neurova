# -*- coding: utf-8 -*-
"""后端启动入口共享 bootstrap：默认地址/端口、优先级、日志级别与运行期装配。

单源约定（OPS-03/06）：
- 默认值 `DEFAULT_HOST = 127.0.0.1`、`DEFAULT_PORT = 9527` 只在这里定义；
  `start_server.py`、`neurova.api.app::run_server`、`scripts.config` 全部引用；
- 解析优先级：显式参数 > 进程环境 > `.env`（loadEnvFile override=False）> 默认；
- `NEUROVA_LOG_LEVEL` 规范化只在这里实现，`start_server.py` 与 `run_server`
  共用同一入口；此前 `start_server` 持有一份实现、`run_server` 完全不读日志键。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional, Tuple

from neurova.core import config
from neurova.core.data_root import repoRoot

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9527

VALID_LOG_LEVEL_NAMES = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
DEFAULT_LOG_LEVEL_NAME = "INFO"


# ---------------------------------------------------------------------------
# 项目解释器（.venv）唯一判据与启动前交接（AGENTS.md §0）
# ---------------------------------------------------------------------------
def projectVenvDir(root: Optional[Path] = None) -> Path:
    """项目虚拟环境目录（仓库根下 `.venv`）；路径口径只此一处。"""
    base = Path(root) if root is not None else repoRoot()
    return base / ".venv"


def projectVenvPython(venvDir: Optional[Path] = None) -> Path:
    """项目 `.venv` 解释器路径（Windows `Scripts/python.exe`；POSIX `bin/python`）。"""
    base = Path(venvDir) if venvDir is not None else projectVenvDir()
    if sys.platform == "win32":
        return base / "Scripts" / "python.exe"
    return base / "bin" / "python"


def projectVenvPip(venvDir: Optional[Path] = None) -> Path:
    """项目 `.venv` 的 pip 路径（平台差异与解释器同源）。"""
    base = Path(venvDir) if venvDir is not None else projectVenvDir()
    if sys.platform == "win32":
        return base / "Scripts" / "pip.exe"
    return base / "bin" / "pip"


def isSameInterpreter(left, right) -> bool:
    """两个解释器路径是否同一份（只做大小写/相对段规范化，不解析符号链接）。"""
    return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(
        os.path.abspath(str(right))
    )


def probeProjectInterpreter(pythonPath, timeout: int = 30) -> bool:
    """项目解释器可用判据：文件在且能跑通 `-c "import sys"`（超时防挂死启动器）。"""
    path = Path(pythonPath)
    if not path.exists():
        return False
    try:
        probe = subprocess.run(
            [str(path), "-c", "import sys"], capture_output=True, timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


def reexecIntoProjectInterpreter(
    projectPython, scriptPath, argv, *, cwd: Optional[str] = None
) -> None:
    """把当前进程交给项目解释器重跑同一脚本（成功交接后不返回）。

    POSIX 用 `os.execve` 原地替换进程；Windows 用 `subprocess.run` 透传退出码后
    `SystemExit`。两平台语义与 start.py 既有交接逐字一致。
    """
    target = str(projectPython)
    script = str(Path(scriptPath).resolve())
    childArgv = [target, script, *[str(part) for part in argv]]
    childCwd = cwd if cwd is not None else str(Path(script).parent)
    if sys.platform == "win32":
        result = subprocess.run(
            childArgv, cwd=childCwd, env=os.environ.copy(), check=False
        )
        raise SystemExit(result.returncode)
    os.execve(target, childArgv, os.environ.copy())


def ensureProjectInterpreter(
    scriptPath,
    argv: Optional[list] = None,
    *,
    root: Optional[Path] = None,
    timeout: int = 30,
) -> bool:
    """宽松交接：项目 `.venv` 可用时把当前进程切到它；否则留在当前解释器。

    面向本地入口（start_server.py / cli.py / scripts/setup_computer_use.py）：
    容器镜像与桌面打包态没有 `.venv`（依赖装进镜像/运行时解释器），留在当前
    解释器是既定部署形态；本地仓库存在可用 `.venv` 时一律交接，避免 AGENTS.md
    §0 描述的系统 Python 静默降级。返回 True 表示已发起交接。
    """
    venvPython = projectVenvPython(projectVenvDir(root) if root is not None else None)
    if isSameInterpreter(sys.executable, venvPython):
        return False
    if not probeProjectInterpreter(venvPython, timeout=timeout):
        return False
    reexecIntoProjectInterpreter(
        venvPython, scriptPath, sys.argv[1:] if argv is None else argv
    )
    return True


def prepareServerEnvironment() -> None:
    """装配 `.env` 并清理宿主代理变量（两个启动入口共用同一顺序）。"""
    config.loadEnvFile()
    config.clearProxyEnv()


def resolveBindAddress(
    host: Optional[str] = None, port: Optional[int] = None
) -> Tuple[str, int]:
    """按「显式参数 > 环境/已加载 .env > 默认」解析监听地址与端口。"""
    resolvedHost = host if host is not None else config.get("NEUROVA_HOST", DEFAULT_HOST)
    resolvedPort = port if port is not None else config.get_int("NEUROVA_PORT", DEFAULT_PORT)
    return str(resolvedHost), int(resolvedPort)


def normalizeLogLevelName(raw: Optional[str] = None) -> str:
    """把 NEUROVA_LOG_LEVEL 规范到 logging/uvicorn 都认识的白名单级别。"""
    if raw is None:
        raw = os.environ.get("NEUROVA_LOG_LEVEL")
    if raw is None:
        return DEFAULT_LOG_LEVEL_NAME
    name = str(raw).strip().upper()
    if name in VALID_LOG_LEVEL_NAMES:
        return name
    logging.getLogger(__name__).warning(
        "NEUROVA_LOG_LEVEL=%r 非法或为空，回退为 %s（可选值：%s）",
        raw,
        DEFAULT_LOG_LEVEL_NAME,
        "/".join(VALID_LOG_LEVEL_NAMES),
    )
    return DEFAULT_LOG_LEVEL_NAME


def resolveLogLevelName(debug: bool = False) -> str:
    """调试开关优先；否则读并规范化 NEUROVA_LOG_LEVEL。"""
    if debug:
        return "DEBUG"
    return normalizeLogLevelName()


def bootstrapRuntimeServices() -> None:
    """端口预检之后的统一运行期预检/装配（torch/进化/RSI 回执/工具防护）。

    每一步失败只告警不阻断启动；`start_server` 与 `run_server` 共用本函数，
    消除入口 #3 缺席这些装配的行为分叉。
    """
    # 安装新版后的数据库自动升级：检测数据版本（库 user_version）并应用未执行迁移。
    # 1.0.0 → 1.0.1-beta1 起引入；数据版本标记命中时零成本跳过。
    try:
        from neurova.core.db_upgrade import ensure_data_upgraded

        _upgrade_report = ensure_data_upgraded()
        if not _upgrade_report.get("skipped"):
            _applied = len(_upgrade_report.get("applied") or [])
            _errors = len(_upgrade_report.get("errors") or [])
            if _applied or _errors:
                print(f"[db_upgrade] 数据库升级：应用 {_applied} 项，错误 {_errors} 项")
    except Exception as upgradeErr:  # noqa: BLE001 - 升级检查失败不阻断启动
        print(f"Warning: 数据库升级检查失败（忽略）: {upgradeErr}")

    try:
        from neurova.core.env_check import preflight_torch_runtime

        preflight_torch_runtime()
    except Exception as envErr:  # noqa: BLE001 - 预检失败不阻断启动
        print(f"Warning: torch 环境预检失败（忽略）: {envErr}")

    try:
        from neurova.evolution.closed_loop import bootstrap_evolution_persistence

        bootstrap_evolution_persistence()
    except Exception as persistErr:  # noqa: BLE001 - 权重恢复失败不阻断启动
        print(f"Warning: 进化权重恢复失败（忽略）: {persistErr}")

    try:
        from neurova.core.data_root import dataLanding

        os.environ.setdefault(
            "NEUROVA_RSI_RECEIPTS", str(dataLanding("evolution", "rsi_receipts.jsonl"))
        )
        os.environ.setdefault(
            "NEUROVA_EVOLUTION_ROLLBACK", str(dataLanding("evolution", "rsi_rollback.json"))
        )
    except Exception as receiptErr:  # noqa: BLE001
        print(f"Warning: 回执路径注入失败（忽略）: {receiptErr}")

    try:
        from neurova.evolution.closed_loop import bootstrap_evolution_protections

        protections = bootstrap_evolution_protections()
        if any(protections.values()):
            print(f"工具层防护已装配: {protections}")
    except Exception as protectErr:  # noqa: BLE001 - 防护装配失败不阻断启动
        print(f"Warning: 工具层防护装配失败（忽略）: {protectErr}")