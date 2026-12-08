# -*- coding: utf-8 -*-
"""可选运行库首启安装（ASR / Browser）。

商店瘦身包为满足上传体积上限，未内置重型运行库。本模块在首次启动时后台
按需安装（不阻塞服务），与模型权重预取同一纪律：

- 每包一次：数据根 `optional_deps/<bundle>.done` 标记；失败不留标记，下次重试；
- 失败隔离：单包失败只记日志，不影响启动与其它包；
- 可关闭：`NEUROVA_OPTIONAL_DEPS=0`；可定制：逗号列表，如 `asr,browser`；
- 诚实：pip 成功但 import 仍失败 → 记 failed，不写标记。

源优先级：PyPI 国内镜像（清华→阿里→官方）；torch 优先 CPU 轮子源
（download.pytorch.org/whl/cpu，避免 CUDA 轮子数 GB），失败回退普通镜像。
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from neurova.core.data_root import dataPath

logger = logging.getLogger(__name__)

OPTIONAL_DEPS_ENV = "NEUROVA_OPTIONAL_DEPS"

#: 包定义：imports 用于就绪判定；pipGroups 依次执行；post 为安装后动作。
BUNDLES = {
    "asr": {
        "imports": ("whisper", "funasr", "torch"),
        "pipGroups": [
            # CPU 轮子源优先；失败时整组回退到普通镜像里的 torch
            {"packages": ["torch==2.14.0"], "index": "https://download.pytorch.org/whl/cpu"},
            {"packages": ["torch==2.14.0"], "index": None},
            {
                "packages": [
                    "funasr==1.4.28",
                    "openai-whisper",
                    "transformers==5.17.0",
                    "sentencepiece==0.2.2",
                    "tiktoken==0.14.0",
                ],
                "index": None,
            },
        ],
        "sizeHint": "~1.5GB（torch CPU + funasr/whisper）",
    },
    "browser": {
        "imports": ("playwright",),
        "pipGroups": [{"packages": ["playwright==1.63.0"], "index": None}],
        "post": [["-m", "playwright", "install", "chromium"]],
        "sizeHint": "~350MB（playwright + chromium）",
    },
}

#: 普通包的镜像链（清华→阿里→官方）
PIP_MIRRORS = [
    "https://pypi.tuna.tsinghua.edu.cn/simple/",
    "https://mirrors.aliyun.com/pypi/simple/",
    "https://pypi.org/simple/",
]

_PIP_TIMEOUT_S = 2400
_started = False
_startLock = threading.Lock()
_installLocks: dict = {}
_installLocksGuard = threading.Lock()


def _markerDir(markerDir: Path | None) -> Path:
    return Path(markerDir) if markerDir else Path(dataPath("optional_deps"))


def requestedBundles() -> list:
    """从环境变量解析要安装的包列表；默认只装 ASR 运行库。"""
    raw = (os.environ.get(OPTIONAL_DEPS_ENV) or "").strip().lower()
    if raw in ("0", "off", "false", "no", "none"):
        return []
    names = [n.strip() for n in raw.split(",") if n.strip()] if raw else ["asr"]
    return [n for n in names if n in BUNDLES]


def _importsAvailable(bundleName: str) -> bool:
    bundle = BUNDLES.get(bundleName) or {}
    for module in bundle.get("imports", ()):
        try:
            if importlib.util.find_spec(module) is None:
                return False
        except (ImportError, ValueError):
            return False
    return True


def _defaultPipRunner(packages, index) -> None:
    mirrors = [index] if index else list(PIP_MIRRORS)
    lastError: Exception | None = None
    for mirror in mirrors:
        cmd = [sys.executable, "-m", "pip", "install", "--no-cache-dir", "-i", mirror, *packages]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=_PIP_TIMEOUT_S
            )
            if proc.returncode == 0:
                return
            lastError = RuntimeError(
                f"pip 退出码 {proc.returncode}: {(proc.stderr or proc.stdout)[-400:]}"
            )
        except Exception as e:  # noqa: BLE001 - 逐镜像降级
            lastError = e
    raise RuntimeError(f"pip 安装失败（{packages}）: {lastError}")


def ensureOptionalBundle(
    bundleName: str,
    pipRunner=None,
    importCheck=None,
    markerDir: Path | None = None,
) -> str:
    """安装一个可选依赖包；返回 installed|skipped|failed: ...。"""
    if bundleName not in BUNDLES:
        return f"failed: 未知可选包 {bundleName}"
    markers = _markerDir(markerDir)
    if (markers / f"{bundleName}.done").is_file():
        return "skipped"
    check = importCheck or (lambda: _importsAvailable(bundleName))
    if check():
        # 运行库已可用（全量包/系统环境）：无需安装，也不必留标记
        return "skipped"

    with _installLocksGuard:
        lock = _installLocks.setdefault(bundleName, threading.Lock())
    with lock:
        if check():
            return "skipped"
        runner = pipRunner or _defaultPipRunner
        bundle = BUNDLES[bundleName]
        try:
            for group in bundle.get("pipGroups", ()):
                runner(group["packages"], group.get("index"))
            for post in bundle.get("post", ()):
                subprocess.run(
                    [sys.executable, *post], capture_output=True, text=True,
                    timeout=_PIP_TIMEOUT_S,
                )
        except Exception as e:  # noqa: BLE001 - 失败留待下次启动重试
            logger.warning("可选依赖安装失败（%s）: %s", bundleName, e)
            return f"failed: {e}"

        importlib.invalidate_caches()
        if not check():
            logger.warning("可选依赖已安装但导入仍不可用（%s）", bundleName)
            return "failed: 安装完成但导入仍失败"
        markers.mkdir(parents=True, exist_ok=True)
        (markers / f"{bundleName}.done").write_text(str(int(time.time())), encoding="utf-8")
        logger.info("可选依赖就绪: %s（%s）", bundleName, bundle.get("sizeHint", ""))
        return "installed"


def ensureOptionalDeps(names=None, **kwargs) -> dict:
    names = requestedBundles() if names is None else names
    return {name: ensureOptionalBundle(name, **kwargs) for name in names}


def startOptionalDeps() -> None:
    """后台安装可选依赖（幂等；env 关闭时直接返回）。"""
    global _started
    names = requestedBundles()
    if not names:
        logger.info("可选依赖安装未启用（%s=%s）", OPTIONAL_DEPS_ENV, os.environ.get(OPTIONAL_DEPS_ENV))
        return
    with _startLock:
        if _started:
            return
        _started = True

    def _run() -> None:
        try:
            logger.info("可选依赖后台安装开始: %s", names)
            logger.info("可选依赖安装结果: %s", ensureOptionalDeps(names))
        except Exception as e:  # noqa: BLE001 - 后台任务不得抛到事件循环
            logger.warning("可选依赖安装任务异常: %s", e)

    threading.Thread(target=_run, name="optional-deps", daemon=True).start()
