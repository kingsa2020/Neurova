# -*- coding: utf-8 -*-
"""子进程输出解码：UTF-8 优先，Windows 本地程序回退 OEM/ANSI 代码页。

为什么需要：Python/UTF-8 子进程输出 UTF-8，而中文 Windows 的 cmd 内置命令与
本地程序按 OEM（cp936）输出；统一按 UTF-8 解码会把中文变成 ``�����``。
尝试顺序 = UTF-8（严格）→ 本机 OEM/ANSI 代码页 → locale 首选 → UTF-8 替换。
UTF-8 合法时永远优先，ASCII 不受影响；只有确实不是 UTF-8 才回退。
"""

import codecs
import locale
import os
from typing import List, Tuple

#: 增量解码为判断编码保留的原始字节上限。超限仍无解码错误 → 按 UTF-8 定稿，
#: 避免长任务（dev server/大构建）把全部输出常驻内存。
RAW_DECODE_CAP_BYTES = 2 * 1024 * 1024


def _windowsCodePages() -> List[int]:
    if os.name != "nt":
        return []
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        return [int(kernel32.GetOEMCP()), int(kernel32.GetACP())]
    except Exception:  # noqa: BLE001 - 取不到代码页就只依赖 locale/UTF-8
        return []


def processOutputEncodingCandidates() -> Tuple[str, ...]:
    """解码候选顺序（UTF-8 恒第一；重复项去掉）。"""
    candidates: List[str] = ["utf-8"]
    seen = {"utf-8"}
    for codePage in _windowsCodePages():
        name = f"cp{codePage}"
        if name not in seen:
            candidates.append(name)
            seen.add(name)
    try:
        preferred = str(locale.getpreferredencoding(False) or "").strip()
    except Exception:  # noqa: BLE001
        preferred = ""
    if preferred and preferred.lower() not in seen:
        candidates.append(preferred)
    return tuple(candidates)


def pickProcessOutputEncoding(raw: bytes) -> str:
    """找出能把整段字节严格解开的第一个编码；全失败返回 utf-8。"""
    for encoding in processOutputEncodingCandidates():
        try:
            raw.decode(encoding)
            return encoding
        except (UnicodeDecodeError, LookupError):
            continue
    return "utf-8"


def decodeProcessOutput(raw: bytes) -> str:
    """批量解码子进程输出（完整字节，无跨块边界问题）。"""
    if not raw:
        return ""
    for encoding in processOutputEncodingCandidates():
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


class ProcessOutputDecoder:
    """流式输出增量解码器（跨块多字节序列不丢，编码切换可重解）。

    ``decode()`` 返回 ``(text, replaced)``：
    - ``replaced=False``：把 text 追加到现有缓冲；
    - ``replaced=True``：检测到非 UTF-8 编码，text 是**全文重解**结果，调用方须
      用它替换整个缓冲（此前按 UTF-8 追加的片段可能是乱码）。
    """

    def __init__(self) -> None:
        self._encoding = "utf-8"
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
        self._raw = bytearray()
        self._locked = False

    @property
    def encoding(self) -> str:
        return self._encoding

    def decode(self, chunk: bytes, final: bool = False) -> Tuple[str, bool]:
        if not self._locked:
            self._raw.extend(chunk)
            try:
                text = self._decoder.decode(chunk, final=final)
            except UnicodeDecodeError:
                encoding = pickProcessOutputEncoding(bytes(self._raw))
                self._encoding = encoding
                self._decoder = codecs.getincrementaldecoder(encoding)(
                    errors="replace"
                )
                text = decodeProcessOutput(bytes(self._raw))
                self._locked = True
                self._raw.clear()
                return text, True
            if final or len(self._raw) > RAW_DECODE_CAP_BYTES:
                self._locked = True
                self._raw.clear()
            return text, False
        text = self._decoder.decode(chunk, final=final)
        return text, False
