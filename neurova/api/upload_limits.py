# -*- coding: utf-8 -*-
"""上传流式读取与字节上限的单一实现（C9）。

原多处端点 `await file.read()` 先全量读入内存再判上限（甚至无上限）；
本模块提供无参 read() 兼容的分块读取与落盘路径，超限抛 UploadTooLargeError，
调用方转 HTTP 413，落盘路径超限时清理半截文件。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

UPLOAD_STREAM_CHUNK_BYTES = 1024 * 1024


class UploadTooLargeError(ValueError):
    def __init__(self, max_bytes: int, total_bytes: int = 0):
        self.max_bytes = int(max_bytes)
        self.total_bytes = int(total_bytes)
        super().__init__(
            f"上传内容超过上限 {self.max_bytes} 字节（已读 {self.total_bytes}）"
        )


async def readUploadBytes(
    file: Any, maxBytes: int, chunkBytes: int = UPLOAD_STREAM_CHUNK_BYTES
) -> bytes:
    """分块读取上传内容并在超过 maxBytes 时立即抛错（不继续把剩余字节读进内存）。"""
    limit = int(maxBytes)
    chunks = []
    total = 0
    while True:
        try:
            chunk = await file.read(chunkBytes)
        except TypeError:
            # 兼容仅实现无参 read() 的简化上传对象/既有测试替身
            chunk = await file.read()
            if chunk:
                total += len(chunk)
                if total > limit:
                    raise UploadTooLargeError(limit, total)
                chunks.append(chunk)
            break
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise UploadTooLargeError(limit, total)
        chunks.append(chunk)
    return b"".join(chunks)


async def streamUploadToFile(
    file: Any, dest: Any, maxBytes: int, chunkBytes: int = UPLOAD_STREAM_CHUNK_BYTES
) -> int:
    """分块写 dest，超限立即中止并删除半截文件；返回最终字节数。"""
    path = Path(dest)
    limit = int(maxBytes)
    total = 0
    try:
        with path.open("wb") as out:
            while True:
                try:
                    chunk = await file.read(chunkBytes)
                except TypeError:
                    chunk = await file.read()
                    if chunk:
                        total += len(chunk)
                        if total > limit:
                            raise UploadTooLargeError(limit, total)
                        out.write(chunk)
                    break
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise UploadTooLargeError(limit, total)
                out.write(chunk)
    except BaseException:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return total
