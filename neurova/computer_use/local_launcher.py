# -*- coding: utf-8 -*-
"""本地文件/URL 打开器：explorer / start 的诚实成败语义。

Windows 的 `explorer.exe` 即使成功打开也返回 1（2026-12-14 面板实测），而
`computer_shell` 以 `returncode == 0` 判成败 → 必误报红叉。把"用系统默认程序
打开某路径"这类命令从 shell 退出码里摘出来，改走 ShellExecute（os.startfile），
成败由系统 API 是否抛出决定。

只拦截**单条、无连接符、目标真实存在**的 explorer/start 命令；其它形态原样交给
shell，不猜测、不改写。
"""

import os
import re
import subprocess
import sys
from typing import Optional

_START_RE = re.compile(r'^\s*start(?:\.exe)?\s+""\s+(?:"([^"]+)"|(\S+))\s*$', re.I)
_EXPLORER_RE = re.compile(r'^\s*explorer(?:\.exe)?\s+(?:"([^"]+)"|(\S+))\s*$', re.I)
_URL_SCHEMES = ("http://", "https://", "file://")
_SHELL_METACHARS = ("&", "|", ";", ">", "<", "\n", "\r")


def parseLocalLaunchCommand(command: str) -> Optional[str]:
    """识别单条 explorer/start 打开命令，返回目标路径/URL；不匹配返回 None。"""
    if os.name != "nt":
        return None
    text = str(command or "").strip()
    if not text or any(ch in text for ch in _SHELL_METACHARS):
        return None
    for pattern in (_START_RE, _EXPLORER_RE):
        matched = pattern.match(text)
        if not matched:
            continue
        target = (matched.group(1) or matched.group(2) or "").strip()
        if not target:
            continue
        if target.lower().startswith(_URL_SCHEMES):
            return target
        path = os.path.expanduser(target)
        from neurova.core.safe_paths import isRemoteDrivePath

        # 失联网络盘（Windows DRIVE_REMOTE）上的 os.path.exists 会阻塞到 SMB 超时；
        # 预存在性不可即时验证，保持原样交 shell（不猜测、不改写）。
        if isRemoteDrivePath(path):
            continue
        if os.path.exists(path):
            return path
    return None


def openLocalTarget(target: str) -> dict:
    """用系统默认程序打开本地文件/URL；成败由系统 API 决定，不伪造。"""
    targetText = str(target or "").strip()
    if not targetText:
        return {"success": False, "error": "缺少打开目标"}
    try:
        if os.name == "nt":
            os.startfile(targetText)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(
                ["open", targetText],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(
                ["xdg-open", targetText],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
        return {"success": True, "opened": targetText}
    except Exception as exc:  # noqa: BLE001 - 系统打开失败如实上报
        return {"success": False, "error": f"打开本地目标失败: {exc}"}
