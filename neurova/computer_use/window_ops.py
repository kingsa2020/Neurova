# -*- coding: utf-8 -*-
"""Win32 窗口/应用生命周期（J4）——launch/activate/resize 的纯函数层。

与 UIA 语义层分开：本模块只做「进程启动 + 窗口框架操作」，不读控件树、
不发键鼠。所有 Win32 调用可注入（user32/getRect/popen），便于单测与
跨平台导入安全（ctypes 只在默认实现里惰性 import）。

纪律：
- activate 必须读回 GetForegroundWindow，未生效如实 suspected_noop；
- resize 必须读回 GetWindowRect，不一致 partial（不谎报 confirmed）；
- Start Menu 名称多匹配时返回候选让调用方拒绝（ambiguous），不猜。
"""
from __future__ import annotations

import difflib
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = [
    "listStartMenuShortcuts",
    "resolveStartMenuApp",
    "launchExecutable",
    "launchShortcut",
    "activateWindow",
    "resizeWindow",
]

_LOCK = threading.RLock()
_CACHE: Dict[str, Any] = {"at": 0.0, "files": []}
_CACHE_TTL_S = 60.0
_SW_RESTORE = 9


def _startMenuRoots() -> List[Path]:
    if os.name != "nt":
        return []
    appdata = os.environ.get("APPDATA") or ""
    programdata = os.environ.get("ProgramData") or r"C:\ProgramData"
    roots = [
        Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        if appdata else None,
        Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    ]
    return [root for root in roots if root is not None and root.is_dir()]


def listStartMenuShortcuts(
    *,
    roots: Optional[List[Path]] = None,
    force: bool = False,
    ttl: float = _CACHE_TTL_S,
) -> List[Path]:
    """枚举 Start Menu 的 .lnk（用户 + 公共；有界缓存）。"""
    with _LOCK:
        now = time.monotonic()
        if (
            roots is None
            and not force
            and _CACHE["files"]
            and now - float(_CACHE["at"] or 0.0) < ttl
        ):
            return list(_CACHE["files"])
        scanRoots = [Path(r) for r in roots] if roots is not None else _startMenuRoots()
        files: List[Path] = []
        for root in scanRoots:
            try:
                files.extend(sorted(root.rglob("*.lnk")))
            except OSError:
                continue
        seen = set()
        deduped: List[Path] = []
        for path in files:
            key = str(path).casefold()
            if key in seen:
                continue
            seen.add(key)
            deduped.append(path)
        if roots is None:
            _CACHE["files"] = deduped
            _CACHE["at"] = now
        return deduped


def resolveStartMenuApp(
    name: str, *, candidates: Optional[List[Path]] = None
) -> Tuple[Optional[Path], List[Path]]:
    """本地化应用名 → 唯一 .lnk；多候选返回 (None, 候选)，不猜。"""
    text = str(name or "").strip().casefold()
    if not text:
        return None, []
    files = list(candidates) if candidates is not None else listStartMenuShortcuts()
    exact = [path for path in files if path.stem.casefold() == text]
    if len(exact) == 1:
        return exact[0], []
    if len(exact) > 1:
        return None, exact
    matches = difflib.get_close_matches(
        text, [path.stem.casefold() for path in files], n=5, cutoff=0.6
    )
    picked = [path for path in files if path.stem.casefold() in set(matches)]
    if len(picked) == 1:
        return picked[0], []
    return None, picked


def launchExecutable(
    executable: str,
    args: Optional[List[str]] = None,
    cwd: Optional[str] = None,
    *,
    popen: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """严格路径启动（argv 分离、cwd 可空、无 shell）。"""
    try:
        path = Path(str(executable)).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        return {"ok": False, "code": "ref_not_found", "error": f"可执行路径非法: {exc}"}
    if not path.is_file():
        return {"ok": False, "code": "ref_not_found", "error": f"可执行文件不存在: {path}"}
    argv = [str(path)]
    for arg in args or []:
        if not isinstance(arg, str):
            return {"ok": False, "code": "missing_params", "error": "args 必须是字符串数组"}
        argv.append(arg)
    cwdPath = None
    if cwd:
        cwdPath = Path(str(cwd)).expanduser().resolve()
        if not cwdPath.is_dir():
            return {"ok": False, "code": "missing_params", "error": f"cwd 不存在: {cwdPath}"}
    runner = popen or subprocess.Popen
    try:
        process = runner(
            argv,
            cwd=str(cwdPath) if cwdPath is not None else None,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except OSError as exc:
        return {"ok": False, "code": "backend_error", "error": f"启动失败: {exc}"}
    return {
        "ok": True,
        "pid": int(getattr(process, "pid", 0) or 0),
        "executable": str(path),
        "args": argv[1:],
        "cwd": str(cwdPath) if cwdPath is not None else None,
    }


def launchShortcut(
    path: Path, *, startfile: Optional[Callable[[str], Any]] = None
) -> Dict[str, Any]:
    """通过 .lnk 启动（覆盖 Start Menu 本地化快捷方式）。"""
    shortcut = Path(path)
    if not shortcut.is_file():
        return {"ok": False, "code": "ref_not_found", "error": f"快捷方式不存在: {shortcut}"}
    runner = startfile or getattr(os, "startfile", None)
    if runner is None:
        return {"ok": False, "code": "unsupported_method",
                "error": "当前平台不支持 .lnk 启动"}
    try:
        runner(str(shortcut))
    except OSError as exc:
        return {"ok": False, "code": "backend_error", "error": f"启动快捷方式失败: {exc}"}
    return {"ok": True, "shortcut": str(shortcut), "pid": 0}


def _user32() -> Any:
    import ctypes

    return ctypes.windll.user32


def _windowRect(user32: Any, hwnd: int) -> Tuple[int, int, int, int]:
    import ctypes
    from ctypes import wintypes

    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise OSError("GetWindowRect 失败")
    return (int(rect.left), int(rect.top),
            int(rect.right - rect.left), int(rect.bottom - rect.top))


def activateWindow(
    hwnd: int,
    *,
    timeout_s: float = 1.0,
    poll_s: float = 0.05,
    user32: Optional[Any] = None,
    sleep: Callable[[float], Any] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> Dict[str, Any]:
    """恢复并置前窗口；读回前台句柄确认，未生效如实 suspected_noop。"""
    try:
        target = int(hwnd)
    except (TypeError, ValueError):
        return {"ok": False, "effect": "refused", "code": "missing_params",
                "reason": "hwnd 须为整数"}
    if target <= 0:
        return {"ok": False, "effect": "refused", "code": "missing_params",
                "reason": "hwnd 须为正整数"}
    u = user32 or _user32()
    try:
        u.ShowWindow(target, _SW_RESTORE)
        u.SetForegroundWindow(target)
    except Exception as exc:  # noqa: BLE001 - 原生调用失败按后端错误
        return {"ok": False, "effect": "refused", "code": "backend_error",
                "reason": f"窗口置前调用失败: {exc}"}
    deadline = now() + max(0.0, float(timeout_s))
    while True:
        try:
            foreground = int(u.GetForegroundWindow() or 0)
        except Exception:  # noqa: BLE001 - 读不到前台按未确认
            foreground = 0
        if foreground == target:
            return {"ok": True, "effect": "confirmed", "hwnd": target, "reason": ""}
        if now() >= deadline:
            break
        sleep(min(max(poll_s, 0.01), max(0.01, deadline - now())))
    return {
        "ok": False,
        "effect": "suspected_noop",
        "hwnd": target,
        "reason": "SetForegroundWindow 未生效（前台锁/提权/窗口不可恢复）",
    }


def resizeWindow(
    hwnd: int,
    rect: Tuple[int, int, int, int],
    *,
    user32: Optional[Any] = None,
    getRect: Optional[Callable[[int], Tuple[int, int, int, int]]] = None,
    tolerance: int = 2,
) -> Dict[str, Any]:
    """MoveWindow 后读回矩形比对；一致 confirmed，不一致 partial。"""
    try:
        target = int(hwnd)
        x, y, width, height = (int(v) for v in rect)
    except (TypeError, ValueError):
        return {"ok": False, "effect": "refused", "code": "missing_params",
                "reason": "hwnd/rect 参数非法"}
    if target <= 0 or width <= 0 or height <= 0:
        return {"ok": False, "effect": "refused", "code": "missing_params",
                "reason": "hwnd 须为正、width/height 必须为正"}
    u = user32 or _user32()
    try:
        moved = u.MoveWindow(target, x, y, width, height, True)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "effect": "refused", "code": "backend_error",
                "reason": f"MoveWindow 调用失败: {exc}"}
    if not moved:
        return {"ok": False, "effect": "suspected_noop",
                "reason": "MoveWindow 返回失败"}
    rectFn = getRect or (lambda handle: _windowRect(u, handle))
    try:
        actual = tuple(int(v) for v in rectFn(target))
    except Exception as exc:  # noqa: BLE001 - 读不回按不可验证
        return {"ok": True, "effect": "unverifiable",
                "reason": f"无法读回窗口矩形: {exc}"}
    expected = (x, y, width, height)
    if all(abs(a - b) <= int(tolerance) for a, b in zip(actual, expected)):
        return {"ok": True, "effect": "confirmed", "rect": actual, "reason": ""}
    return {"ok": True, "effect": "partial", "rect": actual,
            "reason": f"窗口矩形与目标不一致（实际 {actual}，目标 {expected}）"}
