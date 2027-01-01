# -*- coding: utf-8 -*-
"""输入节奏单源（AS-E4）：pyautogui 默认 PAUSE=0.1 是每次调用的隐式等待。

pyautogui 在 `_genericPyAutoGUIChecks` 装饰器里对 click/scroll/press/hotkey/
moveTo/dragTo/write 等每个公开动作结束后 `time.sleep(PAUSE)`（默认 0.1s；
实测 moveTo 同点 100.4ms vs `_pause=False` 0.0ms）。这不是保护，是纯等待：
本仓的等待语义由 `action_result` / `frame_cache.settleSeconds` / 补拍等单源
负责，注入动作本身不需要每调一次白等 100ms。

本模块提供唯一入口 `loadPyAutoGUI()`：导入 pyautogui 并把 `PAUSE` 归零；
`FAILSAFE` 保持默认 True（鼠标移到屏幕角落仍中止自动化）。所有 pyautogui
调用点必须经此入口（守卫：tests/unit/computer_use/test_desktop_key_paste_drag.py
`testAllPyAutoGUIImportsGoThroughPacingLoader`）。
"""
from __future__ import annotations

import threading

__all__ = ["loadPyAutoGUI"]

_LOCK = threading.RLock()


def loadPyAutoGUI():
    """导入 pyautogui 并把隐式 PAUSE 归零（FAILSAFE 不动）；返回模块。"""
    import pyautogui

    with _LOCK:
        if getattr(pyautogui, "PAUSE", 0) != 0:
            pyautogui.PAUSE = 0
    return pyautogui