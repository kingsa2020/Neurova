# -*- coding: utf-8 -*-
"""J9 UIA 可靠性旋钮：search timeout / 进程排除 / 陈旧客户端重建。

契约：
- 后端初始化设置 uiautomation 全局搜索超时（env 可配，默认 2s）；
- NEUROVA_CU_EXCLUDE_PROCESSES 名单内进程的窗口不进枚举/解析（进入 provider
  前按 pid 进程名跳过，不臆造进程名）；
- 连续 5 次后端异常触发 manager 重建（当前调用如实 backend_error，下次换新实例）。
"""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from neurova.computer_use import desktop_uia


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("NEUROVA_CU_UIA_SEARCH_TIMEOUT", raising=False)
    monkeypatch.delenv("NEUROVA_CU_EXCLUDE_PROCESSES", raising=False)
    yield


def test_excluded_processes_parse(monkeypatch):
    monkeypatch.setenv("NEUROVA_CU_EXCLUDE_PROCESSES", " Code.exe , cursor.exe ,,")
    assert desktop_uia.excludedProcesses() == {"code.exe", "cursor.exe"}
    monkeypatch.setenv("NEUROVA_CU_EXCLUDE_PROCESSES", "")
    assert desktop_uia.excludedProcesses() == set()


def test_pid_excluded_by_injected_names(monkeypatch):
    monkeypatch.setenv("NEUROVA_CU_EXCLUDE_PROCESSES", "hung.exe")
    names = {4242: "hung.exe", 5: "notepad.exe"}
    assert desktop_uia.pidExcluded(4242, names.get) is True
    assert desktop_uia.pidExcluded(5, names.get) is False
    assert desktop_uia.pidExcluded(999, names.get) is False  # 查不到进程名不排除


def test_backend_init_sets_global_search_timeout(monkeypatch):
    calls = []
    fake_uia = SimpleNamespace(SetGlobalSearchTimeout=lambda s: calls.append(s))
    monkeypatch.setitem(sys.modules, "uiautomation", fake_uia)
    monkeypatch.setenv("NEUROVA_CU_UIA_SEARCH_TIMEOUT", "3")
    desktop_uia.UiautomationBackend()
    assert calls == [3.0]


def test_backend_init_default_timeout(monkeypatch):
    calls = []
    fake_uia = SimpleNamespace(SetGlobalSearchTimeout=lambda s: calls.append(s))
    monkeypatch.setitem(sys.modules, "uiautomation", fake_uia)
    desktop_uia.UiautomationBackend()
    assert calls == [2.0]


class ExplodingWalkBackend:
    """walk 恒炸的后端替身：模拟 UIA 客户端陈旧。"""

    def __init__(self):
        self.walk_calls = 0

    def available(self):
        return True

    def is_available(self):
        return True

    def get_window(self, window_title=None):
        return {"title": "记事本", "rect": (0, 0, 800, 600), "pid": 1, "hwnd": 1}

    def walk(self, window, max_nodes, max_depth):
        self.walk_calls += 1
        raise RuntimeError("COM sequence broken")


def test_manager_rebuilds_after_five_failures(monkeypatch):
    desktop_uia.reset_desktop_uia_manager()  # 隔离：清掉其他用例留下的单例
    created = []

    def fake_create():
        backend = ExplodingWalkBackend()
        created.append(backend)
        return backend

    monkeypatch.setattr(desktop_uia.DesktopUIAManager, "_create_real_backend",
                        staticmethod(fake_create))
    resets = []
    monkeypatch.setattr(desktop_uia, "reset_desktop_uia_manager",
                        lambda: resets.append(1))

    mgr = desktop_uia.DesktopUIAManager(backend=fake_create())
    for _ in range(4):
        result = mgr.snapshot()
        assert result["success"] is False
    assert resets == []  # 未达阈值不重建

    result = mgr.snapshot()
    assert result["success"] is False
    assert resets == [1]  # 第 5 次触发重建
    fresh = desktop_uia.get_desktop_uia_manager()
    assert fresh is not None and fresh is not mgr  # 单例已换新实例
    assert len(created) == 2  # 新 backend 在重建后首次取用时创建
