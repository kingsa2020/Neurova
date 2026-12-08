# -*- coding: utf-8 -*-
"""首启模型预取：三个模型权重不随包，后台静默拉取。

- embedding（bge-small ONNX）：商店包不再内置，首启拉取（ModelScope Xenova 优先，
  hf-mirror / 自定义直链兜底）；
- TTS（moss-tts-nano）：同上，ModelScope 官方 ONNX 镜像；
- ASR（whisper-base）：本机缺 whisper 运行库时诚实跳过（不拖住启动）。

纪律：**非阻塞**（daemon 线程）、**每模型只拉一次**（数据根标记）、**单模型失败
不影响其它模型**、**可关闭**（`NEUROVA_MODEL_PREFETCH=0`）。
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import threading
import time
from pathlib import Path

from neurova.core.data_root import dataPath

logger = logging.getLogger(__name__)

MODEL_PREFETCH_ENV = "NEUROVA_MODEL_PREFETCH"
ALL_MODELS = ("embedding", "tts", "asr")

_started = False
_startLock = threading.Lock()


def _markerDir(markerDir: Path | None) -> Path:
    return Path(markerDir) if markerDir else Path(dataPath("models", ".prefetch"))


def _markDone(markerDir: Path, name: str) -> None:
    markerDir.mkdir(parents=True, exist_ok=True)
    (markerDir / f"{name}.done").write_text(str(int(time.time())), encoding="utf-8")


def _isDone(markerDir: Path, name: str) -> bool:
    return (markerDir / f"{name}.done").is_file()


def _alreadyAvailable(downloader, name: str) -> bool:
    try:
        if name == "embedding":
            check = getattr(downloader, "is_onnx_embedding_available", None)
            return bool(check and check())
        if name == "tts":
            return bool(downloader.is_model_available("moss-tts-nano"))
        if name == "asr":
            from neurova.asr.model_downloader import is_model_ready

            return bool(is_model_ready("base"))
    except Exception:  # noqa: BLE001 - 就绪探测失败按未就绪处理
        return False
    return False


def prefetchModels(downloader=None, markerDir: Path | None = None, include=None) -> dict:
    """预取指定模型；返回 {模型: downloaded|skipped|failed: ...}。"""
    if downloader is None:
        from neurova.tts.model_downloader import get_model_downloader

        downloader = get_model_downloader()
    markers = _markerDir(markerDir)
    names = ALL_MODELS if include is None else tuple(include)
    results: dict = {}

    for name in names:
        if _isDone(markers, name):
            results[name] = "skipped"
            continue
        if _alreadyAvailable(downloader, name):
            _markDone(markers, name)
            results[name] = "skipped"
            continue
        try:
            if name == "embedding":
                downloader.ensure_onnx_embedding()
            elif name == "tts":
                downloader.ensure_model("moss-tts-nano")
            elif name == "asr":
                if importlib.util.find_spec("whisper") is None:
                    # 商店瘦身包未内置 ASR 运行库：按可选依赖机制先装运行库，
                    # 装不上再诚实跳过（远程 ASR 仍可用）。
                    from neurova.core.optional_deps import (
                        ensureOptionalBundle,
                        requestedBundles,
                    )

                    depStatus = (
                        ensureOptionalBundle("asr")
                        if "asr" in requestedBundles()
                        else "可选依赖安装已关闭"
                    )
                    importlib.invalidate_caches()
                    if importlib.util.find_spec("whisper") is None:
                        results[name] = f"skipped: ASR 运行库未就绪（{depStatus}）"
                        continue
                from neurova.asr.model_downloader import ensure_model as ensureAsrModel

                ensureAsrModel("base")
            else:
                results[name] = "skipped: 未知模型"
                continue
            _markDone(markers, name)
            results[name] = "downloaded"
            logger.info("模型预取完成: %s", name)
        except Exception as e:  # noqa: BLE001 - 单模型失败不拖垮其它模型与启动
            results[name] = f"failed: {e}"
            logger.warning("模型预取失败（%s）: %s", name, e)
    return results


def startModelPrefetch() -> None:
    """启动后台预取（幂等；env 关闭时直接返回）。"""
    global _started
    if (os.environ.get(MODEL_PREFETCH_ENV) or "").strip().lower() in ("0", "off", "false", "no"):
        logger.info("模型预取已由 %s 关闭", MODEL_PREFETCH_ENV)
        return
    with _startLock:
        if _started:
            return
        _started = True

    def _run() -> None:
        try:
            results = prefetchModels()
            logger.info("模型预取结果: %s", results)
        except Exception as e:  # noqa: BLE001 - 后台任务不得抛到事件循环
            logger.warning("模型预取任务异常: %s", e)

    threading.Thread(target=_run, name="model-prefetch", daemon=True).start()
