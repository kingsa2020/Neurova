# -*- coding: utf-8 -*-
"""AS-E6 + AS-E7：UIA 见证/等待调参 + 输入默认值优化。

AS-E6 契约：
- UIA 点击效果见证：超时 0.4→0.2s、轮询 0.1→0.04s；动作后立即读一次（零睡命中）；
- wait_element：先读聚焦子树轻探（backend walk_focused）→ 未命中回落全树快照，
  全树预算 600/40→300/24，轮询自适应起步（40ms 起步倍数退避到 poll_interval_ms 上限）；
- wait_text：轮询同样自适应（OCR 慢调用后短暂等待），region 透传不变。

AS-E7 契约：
- computer_type 默认 interval 0.05→0.01；computer_drag 默认 duration 0.5→0.25；
  默认值单源 `input_defaults`（manager/actions/tool handler/remote/schema 同源）。
"""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest

from neurova.computer_use import actions, desktop_uia, remote_backend
from neurova.tool_layers import computer_ocr_tools, computer_tools
from neurova.tool_layers.tool_executor_impl import ToolExecutor


def _state(**overrides):
    base = {
        "alive": True, "value": None, "toggled": None,
        "focused": False, "pid": 4242, "windows": (100,),
    }
    base.update(overrides)
    return base


class TestEffectWitnessTuning:
    def testConstantsTuned(self):
        assert desktop_uia.EFFECT_WITNESS_TIMEOUT_S == pytest.approx(0.2)
        assert desktop_uia.EFFECT_WITNESS_POLL_S == pytest.approx(0.04)

    def testImmediateReadConfirmsWithoutSleep(self, monkeypatch):
        from tests.unit.computer_use.test_desktop_uia import FakeUIABackend

        sleeps = []
        monkeypatch.setattr(desktop_uia.time, "sleep", lambda s: sleeps.append(s))
        backend = FakeUIABackend()
        backend.effect_states = [_state(), _state(alive=False)]
        mgr = desktop_uia.DesktopUIAManager(backend=backend)
        mgr.snapshot()
        out = mgr.click_element(index=0)
        assert out["action_result"]["effect"] == "confirmed"
        assert sleeps == [], "动作后应立即读见证；已命中不得再睡"

    def testUsesFastPollIntervalAfterMiss(self, monkeypatch):
        from tests.unit.computer_use.test_desktop_uia import FakeUIABackend

        clock = [0.0]
        sleeps = []

        def fakeSleep(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        monkeypatch.setattr(desktop_uia.time, "sleep", fakeSleep)
        monkeypatch.setattr(desktop_uia.time, "monotonic", lambda: clock[0])
        backend = FakeUIABackend()
        backend.effect_states = [_state(), _state(), _state(alive=False)]
        mgr = desktop_uia.DesktopUIAManager(backend=backend)
        mgr.snapshot()
        out = mgr.click_element(index=0)
        assert out["action_result"]["effect"] == "confirmed"
        assert sleeps == [pytest.approx(0.04)], f"见证轮询步长应为 0.04s，实为 {sleeps}"


class _WaitDesktop:
    def __init__(self, snapshots, focused_results=None):
        self.snapshots = list(snapshots)
        self.focused_results = list(focused_results) if focused_results is not None else None
        self.snapshotCalls = []
        self.focusedCalls = []
        self.snapshotCount = 0
        self.focusedCount = 0

    def snapshot(self, *args, **kwargs):
        self.snapshotCalls.append((args, kwargs))
        idx = min(self.snapshotCount, len(self.snapshots) - 1)
        self.snapshotCount += 1
        return self.snapshots[idx]

    def snapshotFocused(self, *args, **kwargs):
        self.focusedCalls.append((args, kwargs))
        if self.focused_results is None:
            return None
        idx = min(self.focusedCount, len(self.focused_results) - 1)
        self.focusedCount += 1
        return self.focused_results[idx]


def _waitExecutor(monkeypatch):
    inst = ToolExecutor.__new__(ToolExecutor)

    async def fakeEmit(self, *args, **kwargs):
        return None

    monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)

    async def fastSleep(_delay):
        return None

    monkeypatch.setattr(computer_tools.asyncio, "sleep", fastSleep)
    return inst


class TestWaitElementTuning:
    @pytest.mark.asyncio
    async def testSnapshotBudgetReduced(self, monkeypatch):
        inst = _waitExecutor(monkeypatch)
        desktop = _WaitDesktop([
            {"success": True, "elements": [{"role": "button", "name": "OK", "index": 0}]},
        ])
        monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: desktop)
        out = await inst._execute_computer_wait_element({"role": "button", "name": "OK"})
        assert out["matched"] is True
        assert desktop.snapshotCalls, "应走全树快照"
        args = desktop.snapshotCalls[0][0]
        assert args[1] <= 300 and args[2] <= 24, (
            f"wait_element 全树快照预算未收窄：max_nodes={args[1]}, max_depth={args[2]}"
        )

    @pytest.mark.asyncio
    async def testFocusedSubtreeProbeComesFirst(self, monkeypatch):
        inst = _waitExecutor(monkeypatch)
        desktop = _WaitDesktop(
            snapshots=[{"success": False, "error": "不应走到全树快照"}],
            focused_results=[{
                "success": True,
                "elements": [{"role": "button", "name": "OK", "index": 0}],
            }],
        )
        monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: desktop)
        out = await inst._execute_computer_wait_element({"role": "button", "name": "OK"})
        assert out["success"] is True and out["matched"] is True
        assert desktop.focusedCalls, "未先读聚焦子树"
        assert desktop.snapshotCalls == [], "聚焦子树命中后不应再做全树快照"

    @pytest.mark.asyncio
    async def testFocusedMissFallsBackToFullSnapshot(self, monkeypatch):
        inst = _waitExecutor(monkeypatch)
        desktop = _WaitDesktop(
            snapshots=[{
                "success": True,
                "elements": [{"role": "button", "name": "OK", "index": 0}],
            }],
            focused_results=[{"success": True, "elements": []}],
        )
        monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: desktop)
        out = await inst._execute_computer_wait_element({"role": "button", "name": "OK"})
        assert out["matched"] is True
        assert len(desktop.focusedCalls) == 1
        assert len(desktop.snapshotCalls) == 1
        args = desktop.snapshotCalls[0][0]
        assert args[1] <= 300 and args[2] <= 24

    @pytest.mark.asyncio
    async def testAdaptivePollStartsShortAndBacksOffBounded(self, monkeypatch):
        inst = ToolExecutor.__new__(ToolExecutor)

        async def fakeEmit(self, *args, **kwargs):
            return None

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
        clock = [0.0]
        sleeps = []

        async def fakeSleep(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        monkeypatch.setattr(computer_tools.asyncio, "sleep", fakeSleep)
        monkeypatch.setattr(computer_tools.time, "monotonic", lambda: clock[0])
        desktop = _WaitDesktop([
            {"success": True, "elements": []},
            {"success": True, "elements": []},
            {"success": True, "elements": [{"role": "button", "name": "OK", "index": 0}]},
        ])
        monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: desktop)
        out = await inst._execute_computer_wait_element({
            "role": "button", "name": "OK", "timeout_ms": 2000, "poll_interval_ms": 250,
        })
        assert out["matched"] is True
        assert len(sleeps) >= 2
        assert 0 < sleeps[0] < 0.25, f"首轮轮询间隔应短于上限，实为 {sleeps}"
        assert sleeps == sorted(sleeps), f"轮询应退避不缩短：{sleeps}"
        assert all(delay <= 0.25 for delay in sleeps)


class TestWaitTextTuning:
    @pytest.mark.asyncio
    async def testAdaptivePollAndRegionPropagation(self, monkeypatch):
        inst = ToolExecutor.__new__(ToolExecutor)

        async def fakeEmit(self, *args, **kwargs):
            return None

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
        clock = [0.0]
        sleeps = []
        regions = []

        async def fakeSleep(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        monkeypatch.setattr(computer_ocr_tools.asyncio, "sleep", fakeSleep)
        monkeypatch.setattr(computer_ocr_tools.time, "monotonic", lambda: clock[0])
        frames = [
            {"success": True, "engine": "fake", "blocks": [], "text": "", "confidence": 0.0},
            {"success": True, "engine": "fake",
             "blocks": [{"text": "Ready", "bbox": [1, 1, 20, 10], "confidence": 0.9}],
             "text": "Ready", "confidence": 0.9},
        ]

        async def fakeFrame(self, region=None):
            regions.append(region)
            idx = min(len(regions) - 1, len(frames) - 1)
            return frames[idx]

        monkeypatch.setattr(ToolExecutor, "_ocrFrame", fakeFrame, raising=False)
        out = await inst._execute_computer_wait_text({
            "text": "Ready", "timeout_ms": 5000, "poll_interval_ms": 300,
            "region": {"x": 1, "y": 2, "width": 30, "height": 40},
        })
        assert out["matched"] is True
        assert regions[0] == (1, 2, 30, 40), "wait_text region 必须透传给 _ocrFrame"
        assert sleeps and 0 < sleeps[0] < 0.3, f"首轮 OCR 等待应短于 poll 上限：{sleeps}"
        assert all(delay <= 0.3 for delay in sleeps)


class FakeFocusedBackend:
    def __init__(self):
        self.calls = []

    def walk_focused(self, max_nodes, max_depth):
        self.calls.append((max_nodes, max_depth))
        return (
            [{
                "role": "edit", "name": "文本编辑器", "rect": (1, 2, 10, 20),
                "value": "hello", "_control": object(),
            }],
            {"depth_truncated": False, "observed_max_depth": 0},
        )


class TestSnapshotFocusedManager:
    def testSnapshotFocusedWrapsWalkFocused(self):
        backend = FakeFocusedBackend()
        mgr = desktop_uia.DesktopUIAManager(backend=backend)
        out = mgr.snapshotFocused(max_nodes=80, max_depth=8)
        assert backend.calls == [(80, 8)]
        assert out is not None and out["success"] is True
        assert out["elements"][0]["role"] == "edit"
        assert out["elements"][0]["index"] == 0
        assert "_control" not in out["elements"][0], "公开元素不得泄漏 COM 句柄"

    def testMissingBackendCapabilityReturnsNone(self):
        mgr = desktop_uia.DesktopUIAManager(backend=object())
        assert mgr.snapshotFocused() is None


class TestInputDefaults:
    def testSingleSourceConstants(self):
        from neurova.computer_use import input_defaults

        assert input_defaults.DEFAULT_TYPE_INTERVAL_SECONDS == pytest.approx(0.01)
        assert input_defaults.DEFAULT_DRAG_DURATION_SECONDS == pytest.approx(0.25)

    def testSignaturesUseTunedDefaults(self):
        from neurova.computer_use import ComputerUseManager

        assert inspect.signature(ComputerUseManager.type_text).parameters["interval"].default == pytest.approx(0.01)
        assert inspect.signature(ComputerUseManager.drag).parameters["duration"].default == pytest.approx(0.25)
        assert inspect.signature(actions.type_text).parameters["interval"].default == pytest.approx(0.01)
        assert inspect.signature(actions.drag).parameters["duration"].default == pytest.approx(0.25)
        assert inspect.signature(remote_backend.RemoteComputerUseManager.type_text).parameters["interval"].default == pytest.approx(0.01)
        assert inspect.signature(remote_backend.RemoteComputerUseManager.drag).parameters["duration"].default == pytest.approx(0.25)

    @pytest.mark.asyncio
    async def testTypeHandlerPassesDefaultInterval(self, monkeypatch):
        recorded = []

        class FakeMgr:
            def type_text(self, text, interval=0.05):
                recorded.append((text, interval))
                return True

        async def fakeEmit(self, *args, **kwargs):
            return None

        async def fakeRefresh(self, *args, **kwargs):
            return None

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
        monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fakeRefresh)
        monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: FakeMgr())
        fakeUia = SimpleNamespace(type_text_semantic=lambda text: None)
        monkeypatch.setattr("neurova.computer_use.desktop_uia.get_desktop_uia_manager", lambda: fakeUia)
        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = SimpleNamespace(current_session_id=None)
        out = await inst._execute_computer_type({"text": "hi"})
        assert out["success"] is True
        assert recorded == [("hi", 0.01)], f"computer_type 默认 interval 应为 0.01：{recorded}"

    @pytest.mark.asyncio
    async def testDragHandlerPassesDefaultDuration(self, monkeypatch):
        recorded = []

        class FakeMgr:
            def drag(self, sx, sy, ex, ey, duration=0.5, button="left"):
                recorded.append((sx, sy, ex, ey, duration, button))
                return True

        async def fakeEmit(self, *args, **kwargs):
            return None

        async def fakeRefresh(self, *args, **kwargs):
            return None

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
        monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fakeRefresh)
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: FakeMgr())
        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = SimpleNamespace(current_session_id=None)
        out = await inst._execute_computer_drag({
            "start_x": 1, "start_y": 2, "end_x": 30, "end_y": 40,
        })
        assert out["success"] is True
        assert recorded and recorded[0][4] == pytest.approx(0.25), (
            f"computer_drag 默认 duration 应为 0.25：{recorded}"
        )

    def testSchemaDescriptionsAdvertiseNewDefaults(self):
        from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS

        typeDesc = COMPUTER_SCHEMAS["computer_type"]["parameters"]["properties"]["interval"]["description"]
        dragDesc = COMPUTER_SCHEMAS["computer_drag"]["parameters"]["properties"]["duration"]["description"]
        assert "0.01" in typeDesc and "0.05" not in typeDesc
        assert "0.25" in dragDesc and "0.5" not in dragDesc.replace("0.25", "")