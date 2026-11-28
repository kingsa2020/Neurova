# -*- coding: utf-8 -*-
"""原子文本落盘（审计 2026-09-11 DATA-P1-2）。

tmp + ``os.replace`` 语义：写盘中途崩溃/断电不会留下半截 JSON——
半截文件会让 ``_load`` 静默清空内存态并在下次保存时覆盖真数据（整库丢失）。
同损坏隔离（``quarantine_corrupt_file``）配套使用。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import weakref
import inspect
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Union

from neurova.core.logger import get_logger

logger = get_logger(__name__)

_PATH_LOCKS: weakref.WeakValueDictionary = weakref.WeakValueDictionary()
_PATH_LOCKS_GUARD = threading.RLock()


@contextmanager
def path_lock(path: Union[str, Path]):
    """串行化进程内同一路径的读改写；键按绝对路径与平台大小写归一。"""
    # 不能用 Path.resolve()：Windows 上文件创建前后可能分别给出普通路径与
    # ``\\?\`` 扩展路径，同一文件会被归一成两个锁键。lexical 绝对路径稳定。
    key = os.path.normcase(os.path.abspath(os.fspath(path)))
    if key.startswith("\\\\?\\"):
        key = key[4:]
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
    with lock:
        yield lock


def json_store_mutation(pathFor: Callable[[], Union[str, Path]]):
    """把同一 JSON 库的业务读—改—写整体置于唯一 ``path_lock``。

    仅用于无外部异步副作用的写函数；需要跨 ``await`` 的适配器/网络链路不得
    持线程锁等待，应在异步动作前后分别重读并校验。路径调用时解析，支持测试
    与延迟装配更换数据根。原子替换仍只由 ``saveJsonStore`` 负责。
    """
    def decorate(fn):
        if inspect.iscoroutinefunction(fn):
            @wraps(fn)
            async def asyncWrapped(*args, **kwargs):
                with path_lock(pathFor()):
                    return await fn(*args, **kwargs)
            return asyncWrapped

        @wraps(fn)
        def syncWrapped(*args, **kwargs):
            with path_lock(pathFor()):
                return fn(*args, **kwargs)
        return syncWrapped
    return decorate


def _atomic_replace(path: Union[str, Path], write: Callable[[Any], None]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with path_lock(p):
        fd, tmpName = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
        tmp = Path(tmpName)
        try:
            with os.fdopen(fd, "wb") as fh:
                fd = None
                write(fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(str(tmp), str(p))
        finally:
            if fd is not None:
                os.close(fd)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                logger.warning("原子写临时文件清理失败: %s", tmp)


def atomic_write_text(path: Union[str, Path], text: str, *, encoding: str = "utf-8") -> None:
    """唯一临时文件 + fsync + 同目录 replace；失败保留完整旧文件。"""
    _atomic_replace(path, lambda fh: fh.write(text.encode(encoding)))


def atomic_write_bytes(path: Union[str, Path], data: bytes) -> None:
    """字节版原子写，与文本写共用单源替换、钉盘与路径锁语义。"""
    _atomic_replace(path, lambda fh: fh.write(data))


def loadJsonStore(path: Union[str, Path], default: Any, *, strict: bool = False) -> Any:
    """读取 JSON 持久化库文件；缺失返回默认，损坏/非对象按 strict 契约处理。

    默认保留既有只读面的 fail-soft 语义并记录 warning。业务写路径必须显式
    ``strict=True``：读取故障向上抛，禁止用空表覆盖现场。
    """
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception as exc:  # noqa: BLE001 - strict 下原样归一为带路径的读取故障
        if strict:
            raise ValueError(f"JSON store unreadable: {p} ({exc})") from exc
        logger.warning("JSON store unreadable, fallback to default: %s (%s)", p, exc)
        return default
    if isinstance(raw, dict):
        return raw
    if strict:
        raise ValueError(f"JSON store top-level is not an object: {p}")
    logger.warning("JSON store top-level is not an object, fallback to default: %s", p)
    return default


def saveJsonStore(path: Union[str, Path], data: Any) -> None:
    """原子写 JSON 持久化库文件（同目录 .tmp 中转 + ``os.replace`` 原子替换）。

    全仓 JSON 库文件写口径单源（P2-26）：序列化格式统一
    ``ensure_ascii=False, indent=2``，落盘语义与 :func:`atomic_write_text` 一致。
    """
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def quarantine_corrupt_file(path: Union[str, Path]) -> str:
    """把解析失败的文件改名隔离（保留现场供人工恢复），返回隔离路径。

    防线语义：损坏文件绝不能留在原路径——否则下次成功加载前的任何
    ``_save`` 都会用内存空态覆盖它。
    """
    p = Path(path)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    quarantined = p.with_name(f"{p.name}.corrupt-{stamp}")
    try:
        os.replace(str(p), str(quarantined))
    except OSError:
        # 改名失败（被占用等）只能原地保留；调用方日志会带上下文
        return str(p)
    return str(quarantined)
