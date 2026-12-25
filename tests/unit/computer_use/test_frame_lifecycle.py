# -*- coding: utf-8 -*-
"""RA-1 快照令牌生命周期（远程操控治理批）。

在既有 frame_registry「当前帧相等」契约之上补齐三层生命周期（不改默认行为：
frame_id 省略仍走旧路径；既有 stale_frame 语义保持）：
- 30s 快速窗直接放行；
- 30–300s 弹性窗：签发时带画面指纹（digest）且当前帧指纹与不可变 originDigest
  汉明距 ≤ 5 → 原地续期（firstIssuedAt/originDigest 不动）；画面变了 →
  frame_changed；无法验证 → frame_expired（fail-closed）；
- >300s（自首次签发起）硬过期 → frame_expired；
- epoch（代次）：暂停/接管/远程切换/屏幕元数据变化递增，旧帧 →
  frame_epoch_changed；
- 拒绝结果回带新签发帧（new_frame_id），供模型直接换用；
- 坐标类工具扩 frame_id 覆盖面；type/key/paste 可选 baseline_frame_id。
"""
from __future__ import annotations

import io
from unittest.mock import MagicMock

import pytest
from PIL import Image

from neurova.computer_use import desktop_pause, foreground_lease, frame_registry
from neurova.tool_executor import ToolExecutor


def _png(color=(255, 255, 255), size=(64, 64), box=None, boxColor=(255, 0, 0)) -> bytes:
    img = Image.new("RGB", size, color)
    if box is not None:
        left, top, width, height = box
        for x in range(left, min(left + width, size[0])):
            for y in range(top, min(top + height, size[1])):
                img.putpixel((x, y), boxColor)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeManager:
    def __init__(self, png: bytes | None = None):
        self._png = png if png is not None else _png()
        self.calls = []

    def screenshot(self, region=None):
        self.calls.append(("screenshot", region))
        return self._png

    def screen_metadata(self, force_refresh=False):
        if force_refresh:
            self.calls.append(("screen_metadata", "force"))
        return {
            "virtual_origin": (0, 0),
            "screen_size": (1280, 720),
            "pixel_size": (1280, 720),
            "scale": 1.0,
        }

    def _get_virtual_screen_metrics(self):
        return (0, 0, 1280, 720)


@pytest.fixture(autouse=True)
def _reset():
    frame_registry.resetForTest()
    desktop_pause.resetForTest()
    foreground_lease.resetForTest()
    frame_registry._setClockForTest(lambda: 0.0)
    yield
    frame_registry.resetForTest()
    desktop_pause.resetForTest()
    foreground_lease.resetForTest()


@pytest.fixture
def executor(monkeypatch):
    inst = ToolExecutor.__new__(ToolExecutor)
    inst._agent = MagicMock()
    inst._agent.current_session_id = None

    async def fake_emit(self, *args, **kwargs):
        return None

    async def fake_refresh(self, *args, **kwargs):
        return None

    monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fake_emit)
    monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fake_refresh)
    yield inst


class TestFrameLifecycleRegistry:
    def test_fresh_within_fast_ttl(self):
        fid = frame_registry.issueFrame("s1", digest=frame_registry.frameDigest(_png()))
        frame_registry._setClockForTest(lambda: 29.0)
        v = frame_registry.validateFrame("s1", fid)
        assert v.ok is True and v.reason == ""

    def test_metadata_stored_not_judged(self):
        fid = frame_registry.issueFrame("s1", {"screen": {"width": 100, "height": 80}})
        info = frame_registry.frameInfo("s1")
        assert info is not None
        assert info["frameId"] == fid
        assert info["metadata"]["screen"]["width"] == 100

    def test_expired_after_elastic_max(self):
        fid = frame_registry.issueFrame("s1", digest=frame_registry.frameDigest(_png()))
        frame_registry._setClockForTest(lambda: 301.0)
        v = frame_registry.validateFrame("s1", fid)
        assert v.ok is False and v.reason == "frame_expired"

    def test_elastic_renew_when_screen_unchanged(self):
        png = _png()
        digest = frame_registry.frameDigest(png)
        fid = frame_registry.issueFrame("s1", digest=digest)
        assert digest, "frameDigest 必须能对真 PNG 产出指纹"
        frame_registry._setClockForTest(lambda: 100.0)
        v = frame_registry.validateFrame("s1", fid, currentDigest=digest)
        assert v.ok is True and v.renewed is True
        info = frame_registry.frameInfo("s1")
        assert info["firstIssuedAt"] == 0.0, "续期不得改动 firstIssuedAt"
        assert info["issuedAt"] == 100.0
        # 续期后仍在首签 300s 硬上限内
        frame_registry._setClockForTest(lambda: 400.0)
        v2 = frame_registry.validateFrame("s1", fid, currentDigest=digest)
        assert v2.ok is False and v2.reason == "frame_expired"

    def test_elastic_rejects_when_screen_changed(self):
        fid = frame_registry.issueFrame("s1", digest=frame_registry.frameDigest(_png()))
        changed = frame_registry.frameDigest(_png(color=(0, 0, 0)))
        frame_registry._setClockForTest(lambda: 100.0)
        v = frame_registry.validateFrame("s1", fid, currentDigest=changed)
        assert v.ok is False and v.reason == "frame_changed"

    def test_elastic_without_digest_fails_closed(self):
        fid = frame_registry.issueFrame("s1")
        frame_registry._setClockForTest(lambda: 31.0)
        v = frame_registry.validateFrame("s1", fid)
        assert v.ok is False and v.reason == "frame_expired"

    def test_epoch_bump_rejects_frame(self):
        fid = frame_registry.issueFrame("s1", digest=frame_registry.frameDigest(_png()))
        frame_registry.bumpEpoch("s1")
        v = frame_registry.validateFrame("s1", fid)
        assert v.ok is False and v.reason == "frame_epoch_changed"

    def test_bump_all_epochs_rejects_every_session(self):
        f1 = frame_registry.issueFrame("s1")
        f2 = frame_registry.issueFrame("s2")
        frame_registry.bumpEpoch(None)
        assert frame_registry.validateFrame("s1", f1).reason == "frame_epoch_changed"
        assert frame_registry.validateFrame("s2", f2).reason == "frame_epoch_changed"

    def test_screen_signature_change_rejects(self):
        fid = frame_registry.issueFrame(
            "s1", {"screen": {"width": 1920, "height": 1080, "scale": 1.0, "virtual_origin": [0, 0]}}
        )
        sig = frame_registry.screenSignature({"pixel_size": (1280, 720), "scale": 1.0, "virtual_origin": (0, 0)})
        v = frame_registry.validateFrame("s1", fid, screenSignature=sig)
        assert v.ok is False and v.reason == "frame_epoch_changed"

    def test_screen_metadata_change_bumps_epoch_on_issue(self):
        frame_registry.issueFrame("s1", {"screen": {"width": 1920, "height": 1080, "scale": 1.0, "virtual_origin": [0, 0]}})
        epoch1 = frame_registry.frameInfo("s1")["epoch"]
        fid2 = frame_registry.issueFrame("s1", {"screen": {"width": 1280, "height": 720, "scale": 1.0, "virtual_origin": [0, 0]}})
        assert frame_registry.frameInfo("s1")["epoch"] == epoch1 + 1
        assert frame_registry.validateFrame("s1", fid2).ok is True

    def test_frame_digest_is_deterministic(self):
        a = frame_registry.frameDigest(_png())
        b = frame_registry.frameDigest(_png())
        c = frame_registry.frameDigest(_png(box=(4, 4, 20, 20)))
        assert a and a == b
        assert c and c != a
        assert frame_registry.checkFresh("s1", "")[0] is False


class TestEpochTriggers:
    def test_pause_bumps_session_epoch(self):
        fid = frame_registry.issueFrame("sess-p")
        desktop_pause.pauseSession("t1", "sess-p", "admin")
        assert frame_registry.validateFrame("sess-p", fid).reason == "frame_epoch_changed"

    def test_pause_all_bumps_all_epochs(self):
        f1 = frame_registry.issueFrame("sess-a")
        f2 = frame_registry.issueFrame("sess-b")
        desktop_pause.pauseAll("t1", "admin")
        assert frame_registry.validateFrame("sess-a", f1).reason == "frame_epoch_changed"
        assert frame_registry.validateFrame("sess-b", f2).reason == "frame_epoch_changed"

    def test_force_release_bumps_previous_holder_epoch(self):
        fid = frame_registry.issueFrame("sess-lease")
        assert foreground_lease.acquireForegroundLease("sess-lease") == "sess-lease"
        foreground_lease.forceRelease()
        assert frame_registry.validateFrame("sess-lease", fid).reason == "frame_epoch_changed"

    def test_remote_bind_change_bumps_current_session_epoch(self):
        from neurova.core import turn_context

        fid = frame_registry.issueFrame("sess-remote")
        turn_context._session_id_var.set("sess-remote")
        try:
            from neurova.computer_use import bind_remote_desktop

            token = bind_remote_desktop(object())
            from neurova.computer_use import unbind_remote_desktop

            unbind_remote_desktop(token)
        finally:
            turn_context._session_id_var.set(None)
        assert frame_registry.validateFrame("sess-remote", fid).reason == "frame_epoch_changed"


class TestCoordinateCoverage:
    @pytest.mark.asyncio
    async def test_click_expired_frame_refused_with_new_frame_id(self, executor, monkeypatch):
        mgr = FakeManager()
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: mgr)
        shot = await executor._execute_computer_screenshot({})
        fid = shot["frame_id"]
        frame_registry._setClockForTest(lambda: 301.0)
        ran = {}

        def fake_click(*args, **kwargs):
            ran["hit"] = True
            return {"success": True}

        monkeypatch.setattr("neurova.computer_use.actions.click_screenshot_point", fake_click)
        out = await executor._execute_computer_click({"x": 1, "y": 2, "frame_id": fid})
        assert ran.get("hit") is None
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "frame_expired"
        assert out["action_result"]["retry"] == "reobserve"
        newFid = out.get("new_frame_id")
        assert newFid and newFid != fid
        assert frame_registry.validateFrame(executor._somSessionKey(), newFid).ok is True

    @pytest.mark.asyncio
    async def test_click_epoch_changed_refused(self, executor, monkeypatch):
        mgr = FakeManager()
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: mgr)
        shot = await executor._execute_computer_screenshot({})
        fid = shot["frame_id"]
        frame_registry.bumpEpoch(executor._somSessionKey())
        ran = {}

        def fake_click(*args, **kwargs):
            ran["hit"] = True
            return {"success": True}

        monkeypatch.setattr("neurova.computer_use.actions.click_screenshot_point", fake_click)
        out = await executor._execute_computer_click({"x": 1, "y": 2, "frame_id": fid})
        assert ran.get("hit") is None
        assert out["action_result"]["refusal_code"] == "frame_epoch_changed"
        assert out.get("new_frame_id")

    @pytest.mark.asyncio
    async def test_drag_honors_frame_id(self, executor, monkeypatch):
        fid = frame_registry.issueFrame(executor._somSessionKey())
        frame_registry.invalidateFrame(executor._somSessionKey())
        ran = {}

        def fake_drag(*args, **kwargs):
            ran["hit"] = True
            return {"success": True}

        monkeypatch.setattr("neurova.computer_use.actions.drag", fake_drag)
        out = await executor._execute_computer_drag(
            {"start_x": 1, "start_y": 2, "end_x": 3, "end_y": 4, "frame_id": fid}
        )
        assert ran.get("hit") is None
        assert out["action_result"]["refusal_code"] == "stale_frame"

    @pytest.mark.asyncio
    async def test_scroll_honors_frame_id(self, executor, monkeypatch):
        fid = frame_registry.issueFrame(executor._somSessionKey())
        frame_registry.invalidateFrame(executor._somSessionKey())
        ran = {}

        def fake_scroll(*args, **kwargs):
            ran["hit"] = True
            return {"success": True}

        monkeypatch.setattr("neurova.computer_use.actions.scroll", fake_scroll)
        out = await executor._execute_computer_scroll(
            {"scroll_x": 0, "scroll_y": -3, "x": 10, "y": 20, "frame_id": fid}
        )
        assert ran.get("hit") is None
        assert out["action_result"]["refusal_code"] == "stale_frame"

    @pytest.mark.asyncio
    async def test_type_honors_baseline_frame_id(self, executor, monkeypatch):
        fid = frame_registry.issueFrame(executor._somSessionKey())
        frame_registry.invalidateFrame(executor._somSessionKey())
        ran = {}

        def fake_type(*args, **kwargs):
            ran["hit"] = True
            return {"success": True}

        monkeypatch.setattr("neurova.computer_use.actions.type_text", fake_type)
        monkeypatch.setattr(
            "neurova.computer_use.desktop_uia.get_desktop_uia_manager",
            lambda: MagicMock(type_text_semantic=lambda text: None),
        )
        out = await executor._execute_computer_type(
            {"text": "abc", "baseline_frame_id": fid}
        )
        assert ran.get("hit") is None
        assert out["action_result"]["refusal_code"] == "stale_frame"

    @pytest.mark.asyncio
    async def test_click_text_honors_frame_id(self, executor, monkeypatch):
        fid = frame_registry.issueFrame(executor._somSessionKey())
        frame_registry.invalidateFrame(executor._somSessionKey())

        async def shouldNotRun(params):
            raise AssertionError("陈旧帧拒绝必须发生在 OCR 点击之前")

        monkeypatch.setattr(executor, "_clickTextCore", shouldNotRun)
        out = await executor._execute_computer_click_text({"text": "确定", "frame_id": fid})
        assert out["action_result"]["refusal_code"] == "stale_frame"


class TestSchemaCoverage:
    def test_optional_frame_params_declared(self):
        from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
        from neurova.tool_executor import _COMPUTER_TOOL_PARAM_KEYS

        for tool in ("computer_drag", "computer_scroll", "computer_click_text"):
            assert "frame_id" in COMPUTER_SCHEMAS[tool]["parameters"]["properties"]
            assert "frame_id" in _COMPUTER_TOOL_PARAM_KEYS[tool]
        for tool in ("computer_type", "computer_key", "computer_paste"):
            assert "baseline_frame_id" in COMPUTER_SCHEMAS[tool]["parameters"]["properties"]
            assert "baseline_frame_id" in _COMPUTER_TOOL_PARAM_KEYS[tool]
