# -*- coding: utf-8 -*-
"""BrowserManager 活动后端按属主解析（Core F-27）。

`_activeByOwner[ownerKey]` 让并发用户的 camofox/playwright 后端互不覆盖；
`_activeBackendFallback` 只保留给直接赋值 `_active_backend` 的旧桩/兼容路径。
"""

from __future__ import annotations

from typing import Any, Optional

from neurova.computer_use.browser_contract import resolveBrowserOwnerKey


def getActiveBackend(manager: Any) -> Optional[Any]:
    ownerKey = resolveBrowserOwnerKey()
    mapping = getattr(manager, "_activeByOwner", None) or {}
    if ownerKey in mapping:
        return mapping[ownerKey]
    return getattr(manager, "_activeBackendFallback", None)


def setActiveBackend(manager: Any, value: Optional[Any]) -> None:
    ownerKey = resolveBrowserOwnerKey()
    mapping = getattr(manager, "_activeByOwner", None)
    if mapping is None:
        mapping = {}
        manager._activeByOwner = mapping
    if value is None:
        mapping.pop(ownerKey, None)
        manager._activeBackendFallback = None
    else:
        mapping[ownerKey] = value
        manager._activeBackendFallback = value


def recordActiveBackend(manager: Any, ownerKey: str, backend: Any) -> None:
    mapping = getattr(manager, "_activeByOwner", None)
    if mapping is None:
        mapping = {}
        manager._activeByOwner = mapping
    mapping[ownerKey] = backend


def clearActiveBackends(manager: Any) -> None:
    mapping = getattr(manager, "_activeByOwner", None)
    if mapping is not None:
        mapping.clear()
    manager._activeBackendFallback = None


__all__ = ["getActiveBackend", "setActiveBackend", "recordActiveBackend", "clearActiveBackends"]
