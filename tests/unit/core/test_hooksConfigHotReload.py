# -*- coding: utf-8 -*-
"""A07-04：hooks.json 变更后自动重载（无需进程重启或显式 reload）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys

from neurova.core.hooks_engine import HookEngine, reset_hook_engine


def _cmd(reason):
    code = f"import sys,json;print(json.dumps({{'decision':'block','reason':'{reason}'}}))"
    return subprocess.list2cmdline([sys.executable, "-c", code])


def _write(cfg, reason):
    cfg.write_text(json.dumps({
        "hooks": {"PreToolUse": [{"command": _cmd(reason)}]}
    }), encoding="utf-8")
    # 确保 mtime 变化（部分文件系统秒级精度/同刻写）
    stat = cfg.stat()
    os.utime(cfg, (stat.st_atime + 2, stat.st_mtime + 2))


def testConfigChangeReloadsWithoutRestart(tmp_path, monkeypatch):
    monkeypatch.delenv("NEUROVA_HOOKS", raising=False)
    cfg = tmp_path / "hooks.json"
    _write(cfg, "v1")
    engine = HookEngine(str(cfg))
    reset_hook_engine()
    try:
        first = engine.run("PreToolUse", {"tool_name": "t"})
        assert first and "v1" in first[0]["reason"], first

        _write(cfg, "v2")
        second = engine.run("PreToolUse", {"tool_name": "t"})
        assert second and "v2" in second[0]["reason"], (
            f"配置更新后仍执行旧 hook（只加载一次）：{second}"
        )

        cfg.unlink()
        third = engine.run("PreToolUse", {"tool_name": "t"})
        assert third == [], f"配置删除后仍执行旧 hook：{third}"
    finally:
        reset_hook_engine()
