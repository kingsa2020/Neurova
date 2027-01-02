# -*- coding: utf-8 -*-
"""R3 原生 click-through / 截图外 HUD（Windows 先行）测试。

红灯锚点（实现前应失败）：
- `neurova.computer_use.native_hud` 不存在——覆盖层只有 Web 面板渲染与 WS 状态帧，
  没有原生窗口、鼠标穿透、截图外显示与 HUD 状态读面；
- `realtime_host` 未把既有 overlay 事件喂给原生 HUD，停止/自终止时不回收 HUD。

覆盖：
- 配置单源（默认关，`NEUROVA_CU_NATIVE_HUD=on` 显式开启，非法值如实标注）；
- 状态模型与前端/后端同语义（buildOverlayStatePayload 归一、revision 单调、TTL 到期、
  clear/clear_all 空态、旧四形状兼容）；
- 渲染计划（frame_px 经既有 screen_metadata 映射到窗口本地坐标，四形状 + notes +
  summary 退化）；
- display affinity 降级链（WDA_EXCLUDEFROMCAPTURE → WDA_MONITOR → 如实 unavailable）；
- 监督装配（默认关不建窗、非 Windows 如实 platform_unsupported、启动失败不拖垮
  实时会话、overlay 事件单源喂 HUD、停止回收）；
- Windows 真窗口测试（真 Win32 API 读回 ex-style / affinity / 绘制状态 / clear）。
"""
from __future__ import annotations

import asyncio
import json
import os
import time

import pytest


# ── 测试替身 ───────────────────────────────────────────────────────


class _FakeAffinityApi:
    """可注入的 affinity API 替身：按 (值→(ok, err)) 脚本模拟设置结果。"""

    def __init__(self, outcomes=None, readback=None):
        self.outcomes = dict(outcomes or {})
        self.readback = dict(readback or {})
        self.calls = []
        self.current = 0

    def setWindowDisplayAffinity(self, hwnd, value):
        self.calls.append(("set", int(hwnd), int(value)))
        ok, err = self.outcomes.get(int(value), (False, 87))
        if ok:
            self.current = int(self.readback.get(int(value), int(value)))
        return ok, err

    def getWindowDisplayAffinity(self, hwnd):
        self.calls.append(("get", int(hwnd)))
        return True, self.current, 0


class _FakeHud:
    """监督装配测试替身：不建真窗口，只记录 start/apply/stop 与状态。"""

    instances = []
    failStart = False
    startError = "window_create_failed: win32_error_0"

    def __init__(self, *, screenMetadata=None, windowTitle=None):
        self.screenMetadata = screenMetadata
        self.windowTitle = windowTitle
        self.running = False
        self.hwnd = 0
        self.error = ""
        self.applied = []
        self.state = {}
        self.stopReason = ""
        type(self).instances.append(self)

    def start(self, timeout=5.0):
        if type(self).failStart:
            self.running = False
            self.error = type(self).startError
            return self.status()
        self.running = True
        self.hwnd = 0x1234
        return self.status()

    def applyState(self, rawState):
        state = dict(rawState or {})
        self.applied.append(state)
        self.state = state
        marks = state.get("marks") or []
        notes = state.get("notes") or []
        return {
            "applied": True,
            "revision": int(state.get("revision") or 0),
            "marks": len(marks),
            "notes": len(notes),
            "cleared": not marks and not notes and not state.get("summary"),
        }

    def stop(self, timeout=3.0, reason="stopped"):
        self.stopReason = str(reason)
        self.running = False
        self.hwnd = 0
        return self.status()

    def status(self):
        return {
            "available": True,
            "running": self.running,
            "hwnd": self.hwnd,
            "error": self.error,
            "reason": "" if self.running else "stopped",
            "state": dict(self.state),
            "render": {
                "revision": int(self.state.get("revision") or 0),
                "marks": len(self.state.get("marks") or []),
                "notes": len(self.state.get("notes") or []),
            },
            "styles": {
                "click_through": True,
                "layered": True,
                "transparent": True,
                "toolwindow": True,
                "topmost": True,
            },
            "display_affinity": {
                "mode": "excluded_from_capture",
                "affinity": 0x11,
                "excluded_from_capture": True,
                "fallback": False,
                "error": "",
            },
        }


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    from neurova.computer_use import desktop_pause, native_hud, realtime_host, realtime_windows
    from neurova.core import cancel_token

    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_host.resetRealtimeHostForTest()
    realtime_windows.resetRuntimesForTest()
    native_hud.resetNativeHudForTest()
    _FakeHud.instances = []
    _FakeHud.failStart = False
    for name in (
        "NEUROVA_CU_NATIVE_HUD",
        "NEUROVA_CU_POLICY_JSON",
        "NEUROVA_CU_HIT_TEST",
        "NEUROVA_REALTIME_WS_URL",
        "NEUROVA_REALTIME_BASE_URL",
        "NEUROVA_REALTIME_MODEL",
        "NEUROVA_REALTIME_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    yield
    realtime_host.resetRealtimeHostForTest()
    realtime_windows.resetRuntimesForTest()
    native_hud.resetNativeHudForTest()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()


def _scope(key="s-hud"):
    from neurova.computer_use.scoped_state import SessionScope

    return SessionScope("t1", key)


def _waitUntil(predicate, timeout=3.0, what="条件"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"等待超时：{what}")


async def _waitUntilAsync(predicate, timeout=3.0, what="条件"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"等待超时：{what}")


# ── 配置单源 ───────────────────────────────────────────────────────


class TestNativeHudConfig:
    def testDefaultOffAndExplicitEnvToggle(self):
        from neurova.computer_use import native_hud as nh

        default = nh.nativeHudConfig({})
        assert default["enabled"] is False
        assert default["source"] == "default"
        assert default["default_enabled"] is False
        assert default["env"] == nh.HUD_ENV

        for raw in ("on", "ON", "1", "true", "yes"):
            cfg = nh.nativeHudConfig({nh.HUD_ENV: raw})
            assert cfg["enabled"] is True, raw
            assert cfg["source"] == "env", raw

        for raw in ("off", "OFF", "0", "false", "no"):
            cfg = nh.nativeHudConfig({nh.HUD_ENV: raw})
            assert cfg["enabled"] is False, raw
            assert cfg["source"] == "env", raw

    def testInvalidEnvHonestlyFallsBackToOff(self):
        from neurova.computer_use import native_hud as nh

        cfg = nh.nativeHudConfig({nh.HUD_ENV: "maybe"})
        assert cfg["enabled"] is False
        assert cfg["source"] == "env_invalid"
        assert cfg["requested"] == "maybe"


# ── 状态模型：单源归一 / revision 单调 / TTL / clear ───────────────


class TestHudOverlayModel:
    def testConsumesCanonicalStateWithMonotonicRevisionAndClear(self):
        from neurova.computer_use import native_hud as nh

        model = nh.HudOverlayModel(clock=lambda: 100.0)
        first = model.apply({
            "marks": [{"shape": "point", "x": 1, "y": 2, "label": "这里"}],
            "notes": [],
            "summary": "",
            "revision": 1,
            "coordinate_space": "frame_px",
        })
        assert first["applied"] is True and first["cleared"] is False
        assert first["revision"] == 1 and first["marks"] == 1

        second = model.apply({
            "marks": [{"shape": "point", "x": 1, "y": 2, "label": "这里"}],
            "notes": [{"text": "  注记 A  ", "x": 3, "y": 4, "color": "#ff0000", "ttlMs": 0}],
            "summary": "",
            "revision": 2,
            "coordinate_space": "frame_px",
        })
        assert second["applied"] is True and second["notes"] == 1
        snap = model.snapshot()
        assert snap["revision"] == 2
        assert snap["notes"][0]["text"] == "注记 A"
        assert snap["notes"][0]["color"] == "#ff0000"
        assert "注记「注记 A」" in snap["summary"]
        assert "指向点 (1.0, 2.0)" in snap["summary"]

        # 旧 revision / 重复 revision 丢弃
        stale = model.apply({
            "marks": [], "notes": [], "summary": "", "revision": 1,
            "coordinate_space": "frame_px",
        })
        assert stale["applied"] is False and stale["ignored"] == "stale_revision"
        dup = model.apply({
            "marks": [], "notes": [], "summary": "", "revision": 2,
            "coordinate_space": "frame_px",
        })
        assert dup["applied"] is False and dup["ignored"] == "stale_revision"
        assert model.snapshot()["notes"][0]["text"] == "注记 A"

        # clear_all 空快照：清空 marks/notes/summary，revision 前进
        cleared = model.apply({
            "marks": [], "notes": [], "summary": "", "revision": 3,
            "coordinate_space": "frame_px",
        })
        assert cleared["applied"] is True and cleared["cleared"] is True
        empty = model.snapshot()
        assert empty["revision"] == 3
        assert empty["marks"] == [] and empty["notes"] == [] and empty["summary"] == ""

    def testNormalizesInvalidPayloadAndDropsStaleSummary(self):
        from neurova.computer_use import native_hud as nh

        model = nh.HudOverlayModel(clock=lambda: 0.0)
        out = model.apply({
            "marks": [{"shape": "hexagon", "x": 1, "y": 2}, {"shape": "box", "x": 1, "y": 2, "width": 0, "height": 4}],
            "notes": [{"text": "   "}],
            "summary": "已清除覆盖层标注",
            "revision": 1,
            "coordinate_space": "frame_px",
        })
        assert out["applied"] is True and out["cleared"] is True
        snap = model.snapshot()
        assert snap["marks"] == [] and snap["notes"] == [] and snap["summary"] == ""

    def testLegacyFourShapePayloadAppliesWithoutAdvancingRevisionCursor(self):
        from neurova.computer_use import native_hud as nh

        model = nh.HudOverlayModel(clock=lambda: 0.0)
        out = model.apply({"marks": [{"shape": "circle", "x": 5, "y": 6, "radius": 3}], "summary": "圈选"})
        assert out["applied"] is True
        snap = model.snapshot()
        assert snap["marks"][0]["shape"] == "circle"
        assert snap["revision"] == 0
        # 实时帧 revision 1 仍可正常推进
        nxt = model.apply({"marks": [], "notes": [], "summary": "", "revision": 1, "coordinate_space": "frame_px"})
        assert nxt["applied"] is True and model.snapshot()["revision"] == 1

    def testTtlExpiryMatchesFrontendSemantics(self):
        from neurova.computer_use import native_hud as nh

        now = [10.0]
        model = nh.HudOverlayModel(clock=lambda: now[0])
        model.apply({
            "marks": [{"shape": "point", "x": 1, "y": 2}],
            "notes": [
                {"id": "n1", "text": "短命", "x": 3, "y": 4, "ttlMs": 500},
                {"id": "n2", "text": "常驻", "ttlMs": 0},
            ],
            "summary": "",
            "revision": 1,
            "coordinate_space": "frame_px",
        }, now=now[0])
        assert len(model.snapshot(now=now[0])["notes"]) == 2

        # 未到期（10.49 < 10.5）仍在
        now[0] = 10.49
        assert len(model.snapshot(now=now[0])["notes"]) == 2

        # 同一注记在新快照里保留原到期时刻（prior > now 则沿用）
        now[0] = 10.2
        model.apply({
            "marks": [{"shape": "point", "x": 1, "y": 2}],
            "notes": [
                {"id": "n1", "text": "短命", "x": 3, "y": 4, "ttlMs": 500},
                {"id": "n2", "text": "常驻", "ttlMs": 0},
            ],
            "summary": "",
            "revision": 2,
            "coordinate_space": "frame_px",
        }, now=now[0])
        now[0] = 10.5
        pruned = model.snapshot(now=now[0])
        assert [n["text"] for n in pruned["notes"]] == ["常驻"]
        assert "短命" not in pruned["summary"]
        assert "常驻" in pruned["summary"]

        # 全部过期且无 marks → 清空（revision 保持）
        now[0] = 200.0
        model.apply({
            "marks": [],
            "notes": [{"id": "n3", "text": "仅此一条", "ttlMs": 100}],
            "summary": "",
            "revision": 3,
            "coordinate_space": "frame_px",
        }, now=now[0])
        now[0] = 200.2
        empty = model.snapshot(now=now[0])
        assert empty["notes"] == [] and empty["marks"] == [] and empty["summary"] == ""
        assert empty["revision"] == 3


class TestHudStatusRedaction:
    def testRedactedStateCarriesHashesNotNoteText(self):
        from neurova.computer_use import native_hud as nh

        state = {
            "marks": [{"shape": "point", "x": 1, "y": 2}],
            "notes": [{"id": "n1", "text": "机密注记 SECRET-9", "x": 3, "y": 4, "color": "#ff0000"}],
            "summary": "指向点 (1.0, 2.0)；注记「机密注记 SECRET-9」",
            "revision": 5,
            "coordinate_space": "frame_px",
        }
        redacted = nh._redactOverlayState(state)
        dumped = json.dumps(redacted, ensure_ascii=False)
        assert "SECRET-9" not in dumped
        assert "机密注记" not in dumped
        assert redacted["revision"] == 5
        assert redacted["marks"][0]["shape"] == "point"
        note = redacted["notes"][0]
        assert note["text_len"] == len("机密注记 SECRET-9")
        assert note["text_sha256"] == nh._sha256Text("机密注记 SECRET-9")
        assert note["x"] == 3 and note["y"] == 4 and note["color"] == "#ff0000"
        assert redacted["summary_len"] == len(state["summary"])
        assert redacted["summary_sha256"] == nh._sha256Text(state["summary"])


# ── 渲染计划：坐标空间与截图一致 ───────────────────────────────────


class TestRenderPlan:
    def testMapsFramePxThroughScreenMetadataToWindowLocal(self):
        from neurova.computer_use import native_hud as nh

        state = {
            "marks": [
                {"shape": "point", "x": 200, "y": 400, "label": "点"},
                {"shape": "box", "x": 100, "y": 50, "width": 300, "height": 200},
                {"shape": "circle", "x": 500, "y": 500, "radius": 100},
                {"shape": "arrow", "from_x": 10, "from_y": 20, "to_x": 30, "to_y": 40},
            ],
            "notes": [
                {"text": "有坐标", "x": 300, "y": 400, "color": "#00ff00"},
                {"text": "无坐标"},
            ],
            "summary": "摘要文本",
            "revision": 7,
            "coordinate_space": "frame_px",
        }
        metadata = {
            "virtual_origin": (0, 0),
            "screen_size": (1920, 1080),
            "pixel_size": (3840, 2160),
            "scale": 2.0,
        }
        plan = nh.buildRenderPlan(state, metadata=metadata, windowRect=(0, 0, 1920, 1080))
        assert plan["scale"] == 2.0 and plan["metadata"] is True
        point = plan["marks"][0]
        assert point["shape"] == "point"
        assert point["x"] == 100.0 and point["y"] == 200.0
        box = plan["marks"][1]
        assert box["x"] == 50.0 and box["y"] == 25.0
        assert box["width"] == 150.0 and box["height"] == 100.0
        circle = plan["marks"][2]
        assert circle["x"] == 250.0 and circle["y"] == 250.0 and circle["radius"] == 50.0
        arrow = plan["marks"][3]
        assert (arrow["from_x"], arrow["from_y"], arrow["to_x"], arrow["to_y"]) == (5.0, 10.0, 15.0, 20.0)

        positioned = plan["notes"][0]
        assert positioned["positioned"] is True
        assert positioned["x"] == 150.0 and positioned["y"] == 200.0
        assert positioned["color"] == "#00ff00"
        detached = plan["notes"][1]
        assert detached["positioned"] is False
        assert detached["left"] >= 0 and detached["top"] >= 0
        assert plan["summary"] == "摘要文本"
        assert plan["revision"] == 7

    def testUnknownCoordinateSpaceLeavesNotesDetached(self):
        from neurova.computer_use import native_hud as nh

        state = {
            "marks": [],
            "notes": [{"text": "未知空间", "x": 10, "y": 20}],
            "summary": "注记「未知空间」",
            "revision": 1,
            "coordinate_space": "device_px",
        }
        plan = nh.buildRenderPlan(state, metadata=None, windowRect=(0, 0, 800, 600))
        assert plan["notes"][0]["positioned"] is False

    def testIdentityFallbackWithoutMetadata(self):
        from neurova.computer_use import native_hud as nh

        state = {
            "marks": [{"shape": "point", "x": 12, "y": 34}],
            "notes": [{"text": "定位", "x": 56, "y": 78}],
            "summary": "",
            "revision": 2,
            "coordinate_space": "frame_px",
        }
        plan = nh.buildRenderPlan(state, metadata=None, windowRect=(0, 0, 1280, 720))
        assert plan["metadata"] is False and plan["scale"] == 1.0
        assert plan["marks"][0]["x"] == 12.0 and plan["marks"][0]["y"] == 34.0
        assert plan["notes"][0]["left"] == 56.0 and plan["notes"][0]["top"] == 78.0


# ── 截图外 affinity 降级链 ──────────────────────────────────────────


class TestDisplayAffinity:
    def testExcludedFromCaptureSuccess(self):
        from neurova.computer_use import native_hud as nh

        api = _FakeAffinityApi({nh.WDA_EXCLUDEFROMCAPTURE: (True, 0)})
        out = nh.applyDisplayAffinity(123, api=api)
        assert out["mode"] == "excluded_from_capture"
        assert out["affinity"] == nh.WDA_EXCLUDEFROMCAPTURE
        assert out["excluded_from_capture"] is True
        assert out["fallback"] is False and out["error"] == ""

    def testFallsBackToMonitorWithHonestError(self):
        from neurova.computer_use import native_hud as nh

        api = _FakeAffinityApi({
            nh.WDA_EXCLUDEFROMCAPTURE: (False, 87),
            nh.WDA_MONITOR: (True, 0),
        })
        out = nh.applyDisplayAffinity(123, api=api)
        assert out["mode"] == "monitor_fallback"
        assert out["affinity"] == nh.WDA_MONITOR
        assert out["excluded_from_capture"] is False
        assert out["fallback"] is True
        assert "excluded_from_capture_failed" in out["error"]

    def testReadbackMismatchFallsBackInsteadOfLying(self):
        from neurova.computer_use import native_hud as nh

        api = _FakeAffinityApi(
            {nh.WDA_EXCLUDEFROMCAPTURE: (True, 0), nh.WDA_MONITOR: (False, 5)},
            readback={nh.WDA_EXCLUDEFROMCAPTURE: 0},
        )
        out = nh.applyDisplayAffinity(123, api=api)
        assert out["mode"] == "none"
        assert out["excluded_from_capture"] is False
        assert "display_affinity_unavailable" in out["error"]

    def testBothUnavailableExposesNoneModeWithError(self):
        from neurova.computer_use import native_hud as nh

        api = _FakeAffinityApi({})
        out = nh.applyDisplayAffinity(123, api=api)
        assert out["ok"] is False
        assert out["mode"] == "none"
        assert out["affinity"] == 0
        assert out["excluded_from_capture"] is False
        assert "display_affinity_unavailable" in out["error"]


# ── 监督装配（开关 / 失败隔离 / 单源喂 HUD / 回收）─────────────────


class TestNativeHudSupervisor:
    def testDisabledByDefaultDoesNotCreateWindow(self, monkeypatch):
        from neurova.computer_use import native_hud as nh

        monkeypatch.setattr(nh, "_platformSupported", lambda: True)
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        scope = _scope("s-off")
        status = nh.startNativeHud(scope)
        assert status["enabled"] is False
        assert status["running"] is False
        assert status["reason"] == "disabled"
        assert _FakeHud.instances == []
        assert nh.applyNativeHudOverlay(scope, {"marks": [], "notes": [], "revision": 1})["applied"] is False
        assert nh.nativeHudStatus(scope)["enabled"] is False
        summary = nh.nativeHudSummary()
        assert summary["enabled"] is False and summary["active_sessions"] == 0

    def testNonWindowsReportsPlatformUnsupported(self, monkeypatch):
        from neurova.computer_use import native_hud as nh

        monkeypatch.setenv(nh.HUD_ENV, "on")
        monkeypatch.setattr(nh, "_platformSupported", lambda: False)
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        scope = _scope("s-plat")
        status = nh.startNativeHud(scope)
        assert status["enabled"] is True
        assert status["available"] is False
        assert status["running"] is False
        assert status["reason"] == "platform_unsupported"
        assert _FakeHud.instances == []

    def testStartApplyStopLifecycleWithInjectedHud(self, monkeypatch):
        from neurova.computer_use import native_hud as nh

        monkeypatch.setenv(nh.HUD_ENV, "on")
        monkeypatch.setattr(nh, "_platformSupported", lambda: True)
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        scope = _scope("s-life")
        status = nh.startNativeHud(scope)
        assert status["enabled"] is True and status["running"] is True
        assert len(_FakeHud.instances) == 1
        assert _FakeHud.instances[0].screenMetadata is None
        # 幂等：重复 start 不新建第二份
        again = nh.startNativeHud(scope)
        assert again["running"] is True and len(_FakeHud.instances) == 1

        applied = nh.applyNativeHudOverlay(scope, {
            "marks": [{"shape": "point", "x": 1, "y": 2}],
            "notes": [], "summary": "指向点 (1.0, 2.0)", "revision": 1,
            "coordinate_space": "frame_px",
        })
        assert applied["applied"] is True
        assert _FakeHud.instances[0].applied[-1]["revision"] == 1
        assert nh.nativeHudStatus(scope)["state"]["revision"] == 1

        stopped = nh.stopNativeHud(scope, reason="user_stop")
        assert stopped["stopped"] is True
        assert _FakeHud.instances[0].running is False
        after = nh.nativeHudStatus(scope)
        assert after["running"] is False
        assert after["reason"] == "user_stop"
        assert nh.stopNativeHud(scope)["stopped"] is False

    def testStartFailureIsExposedAndDoesNotRaise(self, monkeypatch):
        from neurova.computer_use import native_hud as nh

        monkeypatch.setenv(nh.HUD_ENV, "on")
        monkeypatch.setattr(nh, "_platformSupported", lambda: True)
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        _FakeHud.failStart = True
        scope = _scope("s-fail")
        status = nh.startNativeHud(scope)
        assert status["enabled"] is True
        assert status["running"] is False
        assert status["error"] == _FakeHud.startError
        assert nh.applyNativeHudOverlay(scope, {"marks": [], "notes": [], "revision": 1})["applied"] is False

    def testSupervisorReadsScreenMetadataFromManager(self, monkeypatch):
        from neurova.computer_use import native_hud as nh

        monkeypatch.setenv(nh.HUD_ENV, "on")
        monkeypatch.setattr(nh, "_platformSupported", lambda: True)
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        metadata = {
            "virtual_origin": (0, 0), "screen_size": (1920, 1080),
            "pixel_size": (1920, 1080), "scale": 1.0,
        }

        class _Mgr:
            def screen_metadata(self):
                return metadata

        nh.startNativeHud(_scope("s-meta"), manager=_Mgr())
        assert _FakeHud.instances[0].screenMetadata == metadata
        nh.stopNativeHud(_scope("s-meta"))


# ── 与 realtime_host 接线：overlay 单源喂 HUD、停止/自终止回收 ──────


class _Mgr:
    def captureScreenImage(self):
        from PIL import Image

        return Image.new("RGB", (96, 60), (30, 40, 50))

    def screen_metadata(self):
        return None


def _lane(available=True, reason="realtime_protocol_ready", voice=True):
    return {
        "available": available,
        "mode": "realtime_stream" if available else "fallback",
        "reason": "realtime_protocol_ready" if available else reason,
        "fallback": "" if available else "fast_slow",
        "model": "rt-model",
        "realtime": available,
        "stream_enabled": available,
        "voice_available": voice,
        "max_fps": 30.0,
        "max_frame_edge": 1280,
    }


class _Forward:
    def __init__(self):
        self.events = []

    def __call__(self, scope, event):
        self.events.append((scope.sessionKey, dict(event)))


class TestRealtimeHostNativeHudWiring:
    @pytest.mark.asyncio
    async def testOverlayEventsFeedHudFromSingleCanonicalState(self, monkeypatch):
        from neurova.computer_use import native_hud as nh
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setenv(nh.HUD_ENV, "on")
        monkeypatch.setattr(nh, "_platformSupported", lambda: True)
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        provider = rs.LocalDuplexProvider()
        forward = _Forward()
        scope = _scope("s-wire")
        out = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(), provider=provider,
            enableAudio=False, enableFrames=False, eventForward=forward,
        )
        assert out["ok"] is True
        assert len(_FakeHud.instances) == 1
        assert nh.nativeHudStatus(scope)["running"] is True

        provider.queueOverlay({"action": "mark", "shape": "point", "coords": {"x": 1, "y": 2}, "label": "点"})
        provider.queueOverlay({"action": "note", "note": {"text": "看这里", "x": 3, "y": 4, "color": "#ff0000"}})
        provider.queueOverlay({"action": "clear", "scope": "all"})
        provider.queueOverlay({"action": "clear_all"})
        await _waitUntilAsync(
            lambda: len([1 for _, ev in forward.events if ev.get("kind") == "overlay"]) >= 4,
            what="4 条 overlay 事件转发",
        )
        fake = _FakeHud.instances[0]
        await _waitUntilAsync(lambda: len(fake.applied) >= 4, what="HUD 收到 4 次覆盖层状态")
        states = fake.applied[:4]
        assert all(set(s) == {"marks", "notes", "summary", "revision", "coordinate_space"} for s in states)
        assert [s["revision"] for s in states] == [1, 2, 3, 4]
        assert states[0]["marks"][0]["shape"] == "point"
        assert states[1]["notes"][0]["text"] == "看这里"
        assert states[2]["marks"] == [] and states[2]["notes"] == [] and states[2]["summary"] == ""
        assert states[3]["marks"] == [] and states[3]["notes"] == [] and states[3]["revision"] == 4

        stopped = rh.stopRealtimeForSession(scope, reason="user_stop")
        assert stopped["stopped"] is True
        assert fake.running is False
        after = nh.nativeHudStatus(scope)
        assert after["running"] is False and after["reason"] == "user_stop"

    @pytest.mark.asyncio
    async def testHudStartFailureDoesNotBreakRealtimeSession(self, monkeypatch):
        from neurova.computer_use import native_hud as nh
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setenv(nh.HUD_ENV, "on")
        monkeypatch.setattr(nh, "_platformSupported", lambda: True)
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        _FakeHud.failStart = True
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        provider = rs.LocalDuplexProvider()
        forward = _Forward()
        scope = _scope("s-hudfail")
        out = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(), provider=provider,
            enableAudio=False, enableFrames=False, eventForward=forward,
        )
        assert out["ok"] is True
        assert rh.getRealtimeEntry(scope) is not None
        hud = nh.nativeHudStatus(scope)
        assert hud["enabled"] is True and hud["running"] is False
        assert hud["error"] == _FakeHud.startError

        provider.queueOverlay({"action": "note", "note": {"text": "仍可广播"}})
        await _waitUntilAsync(
            lambda: any(ev.get("kind") == "overlay" for _, ev in forward.events),
            what="HUD 失败时 overlay 仍转发",
        )
        assert rh.stopRealtimeForSession(scope)["stopped"] is True

    @pytest.mark.asyncio
    async def testSessionSelfEndStopsHud(self, monkeypatch):
        from neurova.computer_use import native_hud as nh
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setenv(nh.HUD_ENV, "on")
        monkeypatch.setattr(nh, "_platformSupported", lambda: True)
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        scope = _scope("s-selfend-hud")
        out = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(),
            provider=rs.LocalDuplexProvider(), enableAudio=False, enableFrames=False,
        )
        assert out["ok"] is True
        entry = rh.getRealtimeEntry(scope)
        assert _FakeHud.instances and _FakeHud.instances[0].running is True
        entry.runtime.session.stop("provider_disconnected:connection_lost")
        await _waitUntilAsync(lambda: entry.pumpTask.done(), what="泵送退出")
        await _waitUntilAsync(lambda: nh.nativeHudStatus(scope)["running"] is False, what="HUD 随会话回收")
        assert _FakeHud.instances[0].running is False

    @pytest.mark.asyncio
    async def testHudDisabledByDefaultInHostStart(self, monkeypatch):
        from neurova.computer_use import native_hud as nh
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setattr(nh, "_platformSupported", lambda: True)
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        scope = _scope("s-default-off")
        out = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(),
            provider=rs.LocalDuplexProvider(), enableAudio=False, enableFrames=False,
        )
        assert out["ok"] is True
        assert _FakeHud.instances == []
        hud = nh.nativeHudStatus(scope)
        assert hud["enabled"] is False and hud["running"] is False and hud["reason"] == "disabled"
        rh.stopRealtimeForSession(scope)


class TestComputerStatusNativeHudBlock:
    @pytest.mark.asyncio
    async def testStatusToolCarriesNativeHudBlock(self, monkeypatch):
        from types import SimpleNamespace

        from neurova.computer_use import stream_lane as sl
        from neurova.tool_layers.computer_insight_tools import ComputerInsightToolsMixin

        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
        )
        monkeypatch.setattr(
            "neurova.computer_use.mode_resolver.statusBlock",
            lambda **kw: {"mode": "fast", "reason": "test"},
        )
        monkeypatch.setattr(
            sl, "resolveStreamLane",
            lambda **kw: {"available": False, "mode": "fallback",
                          "reason": "no_realtime_capability", "fallback": "fast_slow"},
        )

        class Dummy(ComputerInsightToolsMixin):
            def __init__(self):
                self._agent = SimpleNamespace(current_session_id="s1")

            def _agent_identity(self):
                return "u1", "a1"

        out = await Dummy()._execute_computer_status({})
        assert out["success"] is True
        block = out["native_hud"]
        assert block["enabled"] is False
        assert block["running"] is False
        assert block["reason"] == "disabled"
        assert block["default_enabled"] is False


# ── Windows 真窗口：真 Win32 API 读回样式 / affinity / 绘制 / clear ──


@pytest.mark.skipif(os.name != "nt", reason="Windows 原生 HUD 窗口")
class TestNativeHudWin32:
    def testRealWindowClickThroughAffinityRenderClearAndStop(self):
        from neurova.computer_use import native_hud as nh

        hud = nh.NativeOverlayHud(windowTitle="NeurovaOverlayHud-unit")
        try:
            status = hud.start(timeout=5.0)
            assert status["running"] is True, status
            hwnd = status["hwnd"]
            assert hwnd

            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            getLong = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            getLong.argtypes = [wintypes.HWND, ctypes.c_int]
            getLong.restype = ctypes.c_ssize_t
            ex = int(getLong(wintypes.HWND(hwnd), -20)) & 0xFFFFFFFF
            assert ex & nh.WS_EX_LAYERED
            assert ex & nh.WS_EX_TRANSPARENT
            assert ex & nh.WS_EX_TOOLWINDOW
            assert ex & nh.WS_EX_TOPMOST
            assert status["styles"]["click_through"] is True
            assert status["styles"]["layered"] is True
            assert status["styles"]["transparent"] is True
            assert status["styles"]["toolwindow"] is True
            assert status["styles"]["topmost"] is True

            user32.GetWindowDisplayAffinity.argtypes = [
                wintypes.HWND, ctypes.POINTER(wintypes.DWORD)
            ]
            user32.GetWindowDisplayAffinity.restype = wintypes.BOOL
            dw = wintypes.DWORD(0)
            assert user32.GetWindowDisplayAffinity(wintypes.HWND(hwnd), ctypes.byref(dw))
            affinity = int(dw.value)
            aff = status["display_affinity"]
            assert aff["affinity"] == affinity
            if affinity == nh.WDA_EXCLUDEFROMCAPTURE:
                assert aff["mode"] == "excluded_from_capture"
                assert aff["excluded_from_capture"] is True and aff["fallback"] is False
            elif affinity == nh.WDA_MONITOR:
                assert aff["mode"] == "monitor_fallback"
                assert aff["excluded_from_capture"] is False and aff["fallback"] is True
                assert aff["error"]
            else:
                assert aff["mode"] == "none"
                assert aff["excluded_from_capture"] is False and aff["error"]

            # WS_EX_TRANSPARENT + LAYERED：命中测试不应返回 HUD 窗口自身
            class _Point(ctypes.Structure):
                _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

            user32.WindowFromPoint.argtypes = [_Point]
            user32.WindowFromPoint.restype = wintypes.HWND
            rect = status["window"]["rect"]
            cx = (int(rect["left"]) + int(rect["right"])) // 2
            cy = (int(rect["top"]) + int(rect["bottom"])) // 2
            hit = user32.WindowFromPoint(_Point(cx, cy))
            assert int(hit or 0) != int(hwnd)

            # 应用 mark + note（含颜色/坐标）：真绘制状态可读
            applied = hud.applyState({
                "marks": [{"shape": "point", "x": 10, "y": 20, "label": "点"}],
                "notes": [{
                    "text": "单元测试注记", "x": 30, "y": 40,
                    "color": "#ff0000", "ttlMs": 0,
                }],
                "summary": "",
                "revision": 1,
                "coordinate_space": "frame_px",
            })
            assert applied["applied"] is True
            _waitUntil(
                lambda: (s := hud.status())["render"]["paint_count"] >= 1
                and s["render"]["revision"] == 1,
                what="首次绘制 rev1",
            )
            st = hud.status()
            assert st["render"]["marks"] == 1
            assert st["render"]["notes"] == 1
            noteDigest = nh._sha256Text("单元测试注记")
            assert st["render"]["note_lens"] == [len("单元测试注记")]
            assert st["render"]["note_hashes"] == [noteDigest]
            assert st["state"]["revision"] == 1
            assert st["state"]["notes"][0]["text_sha256"] == noteDigest
            assert st["state"]["notes"][0]["text_len"] == len("单元测试注记")
            assert "text" not in st["state"]["notes"][0]
            assert "单元测试注记" not in json.dumps(st, ensure_ascii=False)
            assert st["window"]["visible"] is True

            # 旧 revision 丢弃，不清屏
            stale = hud.applyState({
                "marks": [], "notes": [], "summary": "", "revision": 1,
                "coordinate_space": "frame_px",
            })
            assert stale["applied"] is False and stale["ignored"] == "stale_revision"
            assert hud.status()["render"]["notes"] == 1

            # clear_all（revision 2）：绘制状态清空
            cleared = hud.applyState({
                "marks": [], "notes": [], "summary": "", "revision": 2,
                "coordinate_space": "frame_px",
            })
            assert cleared["applied"] is True and cleared["cleared"] is True
            _waitUntil(
                lambda: (s := hud.status())["render"]["revision"] == 2,
                what="clear 后重绘 rev2",
            )
            st = hud.status()
            assert st["render"]["marks"] == 0 and st["render"]["notes"] == 0
            assert st["render"]["note_hashes"] == []
            assert st["render"]["summary_len"] == 0 and st["render"]["summary_sha256"] == ""
            assert st["state"]["marks"] == [] and st["state"]["notes"] == []
            assert st["state"]["summary_len"] == 0 and st["state"]["summary_sha256"] == ""
        finally:
            final = hud.stop(timeout=3.0)
        assert final["running"] is False
        assert final["hwnd"] == 0
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        assert user32.IsWindow(wintypes.HWND(hwnd)) == 0

    def testRealWindowTtlExpiryPrunesAndRepaints(self):
        from neurova.computer_use import native_hud as nh

        hud = nh.NativeOverlayHud(windowTitle="NeurovaOverlayHud-ttl")
        try:
            assert hud.start(timeout=5.0)["running"] is True
            hud.applyState({
                "marks": [],
                "notes": [{"id": "ttl1", "text": "短时注记", "ttlMs": 500}],
                "summary": "",
                "revision": 1,
                "coordinate_space": "frame_px",
            })
            _waitUntil(
                lambda: (s := hud.status())["render"]["revision"] == 1
                and s["render"]["notes"] == 1,
                what="TTL 注记首次绘制",
            )
            _waitUntil(
                lambda: (s := hud.status())["render"]["notes"] == 0
                and s["render"]["note_hashes"] == [],
                timeout=4.0,
                what="TTL 到期后剔除并重绘",
            )
            st = hud.status()
            assert st["state"]["notes"] == []
            assert st["state"]["summary_len"] == 0 and st["state"]["summary_sha256"] == ""
            assert st["state"]["revision"] == 1
        finally:
            hud.stop(timeout=3.0)
