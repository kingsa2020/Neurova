# -*- coding: utf-8 -*-
"""B14（残余）：protectedDataPaths 按数据根 env 缓存，不逐路径重复解析保护根。"""
from __future__ import annotations

from pathlib import Path

from neurova.security import protected_paths as pp


def testProtectedDataPathsMemoizedPerEnv(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "root"))
    monkeypatch.delenv("NEUROVA_HOOKS_CONFIG", raising=False)
    resolveCalls = []
    original = Path.resolve

    def spy(self, *args, **kwargs):
        resolveCalls.append(str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", spy)
    first = pp.protectedDataPaths()
    assert first
    runCountAfterFirst = len(resolveCalls)
    second = pp.protectedDataPaths()
    assert second == first
    assert len(resolveCalls) == runCountAfterFirst, "同 env 再次取保护根仍重复 resolve/解析"

    monkeypatch.setenv("NEUROVA_HOOKS_CONFIG", str(tmp_path / "hooks.json"))
    third = pp.protectedDataPaths()
    assert str(tmp_path / "hooks.json") in third, "env 变更后缓存应失效重算"
