# -*- coding: utf-8 -*-
"""J4 App/窗口生命周期（win32 窗口操作纯函数 + 工具面）。

锁定：
- Start Menu 本地化名精确/模糊解析，多匹配不猜（ambiguous）；
- executable 严格路径 + argv/cwd，失败不启动；
- activate 校验 GetForegroundWindow（失败 suspected_noop，不谎报 confirmed）；
- resize 读回 GetWindowRect 比对（不一致 partial）。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


class FakePopen:
    last = None

    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.kwargs = kwargs
        self.pid = 4321
        FakePopen.last = self


class FakeUser32:
    def __init__(self, foreground=100):
        self.foreground = foreground
        self.calls = []

    def ShowWindow(self, hwnd, cmd):
        self.calls.append(("ShowWindow", hwnd, cmd))
        return True

    def SetForegroundWindow(self, hwnd):
        self.calls.append(("SetForegroundWindow", hwnd))
        return True

    def GetForegroundWindow(self):
        return self.foreground

    def MoveWindow(self, hwnd, x, y, width, height, repaint):
        self.calls.append(("MoveWindow", hwnd, x, y, width, height, repaint))
        return True


def test_resolve_start_menu_exact_and_ambiguous(tmp_path):
    from neurova.computer_use import window_ops

    first = tmp_path / "记事本.lnk"
    second = tmp_path / "计算器.lnk"
    first.write_bytes(b"x")
    second.write_bytes(b"x")

    target, candidates = window_ops.resolveStartMenuApp("记事本", candidates=[first, second])
    assert target == first
    assert candidates == []

    dup_dir = tmp_path / "dup"
    dup_dir.mkdir()
    dup = dup_dir / "记事本.lnk"
    dup.write_bytes(b"x")
    target2, candidates2 = window_ops.resolveStartMenuApp(
        "记事本", candidates=[first, second, dup]
    )
    assert target2 is None
    assert set(candidates2) == {first, dup}


def test_resolve_start_menu_no_match(tmp_path):
    from neurova.computer_use import window_ops

    target, candidates = window_ops.resolveStartMenuApp("不存在", candidates=[])
    assert target is None
    assert candidates == []


def test_launch_executable_rejects_missing_path(tmp_path):
    from neurova.computer_use import window_ops

    result = window_ops.launchExecutable(
        str(tmp_path / "missing.exe"), popen=FakePopen
    )
    assert result["ok"] is False
    assert result["code"] == "ref_not_found"


def test_launch_executable_argv_and_cwd(tmp_path, monkeypatch):
    from neurova.computer_use import window_ops

    result = window_ops.launchExecutable(
        sys.executable, ["-c", "print(1)"], cwd=str(tmp_path), popen=FakePopen
    )
    assert result["ok"] is True
    assert result["pid"] == 4321
    assert FakePopen.last.argv == [sys.executable, "-c", "print(1)"]
    assert FakePopen.last.kwargs["cwd"] == str(tmp_path)


def test_activate_confirmed_when_foreground_matches():
    from neurova.computer_use import window_ops

    user32 = FakeUser32(foreground=100)
    result = window_ops.activateWindow(100, timeout_s=0, user32=user32)
    assert result["effect"] == "confirmed"
    assert ("ShowWindow", 100, 9) in user32.calls
    assert ("SetForegroundWindow", 100) in user32.calls


def test_activate_suspected_noop_when_foreground_other():
    from neurova.computer_use import window_ops

    user32 = FakeUser32(foreground=999)
    result = window_ops.activateWindow(100, timeout_s=0, user32=user32)
    assert result["effect"] == "suspected_noop"
    assert "前台" in result["reason"]


def test_resize_partial_when_rect_mismatch():
    from neurova.computer_use import window_ops

    user32 = FakeUser32()
    result = window_ops.resizeWindow(
        100, (10, 20, 800, 600), user32=user32,
        getRect=lambda hwnd: (10, 20, 700, 600),
    )
    assert result["effect"] == "partial"
    assert ("MoveWindow", 100, 10, 20, 800, 600, True) in user32.calls


def test_resize_confirmed_when_rect_matches():
    from neurova.computer_use import window_ops

    result = window_ops.resizeWindow(
        100, (10, 20, 800, 600), user32=FakeUser32(),
        getRect=lambda hwnd: (11, 20, 800, 599),
    )
    assert result["effect"] == "confirmed"


class DummyTools:
    def __init__(self, windows):
        self._windows = windows
        self.events = []

    def _desktop_uia(self):
        return SimpleNamespace(
            list_windows=lambda limit=50: {
                "success": True,
                "count": len(self._windows),
                "windows": self._windows,
            }
        )

    async def _emit_computer_event(self, tool, params, result, **kwargs):
        self.events.append((tool, params, result))


def _mixin():
    from neurova.tool_layers.computer_tools import ComputerToolsMixin

    return type("Dummy", (DummyTools, ComputerToolsMixin), {})


def test_window_control_ambiguous_ref():
    cls = _mixin()
    dummy = cls([
        {"hwnd": 1, "title": "Note A"},
        {"hwnd": 2, "title": "Note B"},
    ])
    result = asyncio.run(
        dummy._execute_computer_window_control(
            {"action": "activate", "window_title": "Note"}
        )
    )
    assert result["success"] is False
    assert result["code"] == "ambiguous_ref"
    assert result["action_result"]["refusal_code"] == "ambiguous_ref"


def test_window_control_activate_suspected_noop(monkeypatch):
    from neurova.computer_use import window_ops

    monkeypatch.setattr(
        window_ops,
        "activateWindow",
        lambda hwnd, **kwargs: {
            "ok": False, "effect": "suspected_noop",
            "reason": "SetForegroundWindow 未生效（前台锁/提权/窗口不可恢复）",
        },
    )
    cls = _mixin()
    dummy = cls([{"hwnd": 1, "title": "Note"}])
    result = asyncio.run(
        dummy._execute_computer_window_control(
            {"action": "activate", "window_title": "Note"}
        )
    )
    assert result["success"] is True
    assert result["action_result"]["effect"] == "suspected_noop"
    assert "warning" in result


def test_launch_app_name_not_found(monkeypatch):
    from neurova.computer_use import window_ops

    monkeypatch.setattr(
        window_ops, "resolveStartMenuApp", lambda name, **kwargs: (None, [])
    )
    cls = _mixin()
    dummy = cls([])
    result = asyncio.run(
        dummy._execute_computer_launch_app({"name": "不存在"})
    )
    assert result["success"] is False
    assert result["code"] == "ref_not_found"
    assert result["action_result"]["refusal_code"] == "ref_not_found"


def test_launch_app_executable_ok(monkeypatch):
    from neurova.computer_use import window_ops

    monkeypatch.setattr(
        window_ops,
        "launchExecutable",
        lambda executable, args, cwd: {
            "ok": True, "pid": 9, "executable": executable, "args": args, "cwd": cwd,
        },
    )
    cls = _mixin()
    dummy = cls([])
    result = asyncio.run(
        dummy._execute_computer_launch_app({"executable": "C:/x.exe", "args": []})
    )
    assert result["success"] is True
    assert result["pid"] == 9
    assert result["action_result"]["effect"] == "unverifiable"
