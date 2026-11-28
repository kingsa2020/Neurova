"""MemoryManager 旧模块补丁接缝。"""
from __future__ import annotations

import sys


def resolveManagerSymbol(ownerGlobals: dict, symbolName: str):
    facade = sys.modules.get("neurova.cognitive_layers.memory_layer.manager")
    if facade is None:
        return ownerGlobals[symbolName]
    originals = getattr(facade, "_LEGACY_SYMBOL_ORIGINALS", {})
    if symbolName not in originals:
        return ownerGlobals[symbolName]
    if symbolName == "_default_manager" and symbolName in facade.__dict__:
        return facade.__dict__[symbolName]
    original = originals[symbolName]
    current = getattr(facade, symbolName, original)
    return current if current is not original else ownerGlobals[symbolName]


class ManagerLoggerProxy:
    def __init__(self, fallback) -> None:
        self._fallback = fallback

    def __getattr__(self, attributeName: str):
        facade = sys.modules.get("neurova.cognitive_layers.memory_layer.manager")
        target = facade.logger if facade is not None else self._fallback
        return getattr(target, attributeName)
