# -*- coding: utf-8 -*-
"""AS-E5：快批帧管线减负（内存 PIL 帧 + 快差分 + 免逐步全屏 PNG 编解码）。

病根（实测）：每步 `captureFrame` 走 `manager.screenshot()` 编全屏 PNG（56.7ms）
再 `framesDiffer` 解码两张 PNG + Python 像素循环（41.7ms）；`effect_check` 区域
差分还把两张全屏 PNG 解码后重新编码裁剪 PNG。单步固定开销 ≈155ms。

本片契约：
- `ComputerUseManager.captureScreenImage()` 抓内存 RGB 图像（不编 PNG/JPEG）；
- `frame_cache.captureFrame(..., cache=False)` 优先走内存图路径（不占 LRU、不编 PNG），
  无原始抓取能力的 manager 仍回退 bytes 路径（测试替身/远端兼容）；
- `evidence_frames.framesDifferImages` 直接对 PIL 图像差分（numpy 加速，契约与
  `framesDiffer` 同向），`cropFrameRegion` 在内存里裁剪不重编 PNG；
- 快批步骤把像素载荷（PIL Image 或 bytes）贯穿 settle → effect_check → 批末签发；
  仅在批末需要 frame 字节时编码一次 PNG。
"""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from PIL import Image

from neurova.computer_use import action_result as ar
from neurova.computer_use import effect_check as ec
from neurova.computer_use import evidence_frames as ef
from neurova.computer_use import frame_cache as fc
from neurova.computer_use import frame_registry
from neurova.computer_use.scoped_state import SessionScope


def _image(size=(120, 90), color=(255, 255, 255), box=None, boxColor=(0, 0, 0)) -> Image.Image:
    img = Image.new("RGB", size, color)
    if box is not None:
        left, top, width, height = box
        for x in range(left, min(left + width, size[0])):
            for y in range(top, min(top + height, size[1])):
                img.putpixel((x, y), boxColor)
    return img


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _resetFrames():
    fc.resetForTest()
    frame_registry.resetForTest()
    yield
    fc.resetForTest()
    frame_registry.resetForTest()


class TestRawImageCapture:
    def testManagerCaptureScreenImageReturnsRgbPilWithoutScreenshotEncoding(self, monkeypatch):
        from neurova.computer_use import ComputerUseManager

        calls = []
        raw = _image((40, 30), (10, 20, 30))

        def fakeGrab(**kwargs):
            calls.append(dict(kwargs))
            return raw

        monkeypatch.setattr("PIL.ImageGrab.grab", fakeGrab)
        manager = ComputerUseManager.__new__(ComputerUseManager)
        got = manager.captureScreenImage()
        assert got is raw
        assert calls and calls[0].get("all_screens") is True

    def testCaptureFrameRawUsesImageAndSkipsScreenshot(self):
        scope = SessionScope("t1", "s1")
        raw = _image((64, 48), (200, 0, 0))

        class _Mgr:
            def __init__(self):
                self.rawCalls = 0
                self.screenshotCalls = 0

            def captureScreenImage(self):
                self.rawCalls += 1
                return raw

            def screenshot(self, region=None, **kwargs):
                self.screenshotCalls += 1
                raise AssertionError("内存帧路径不得调用全屏 PNG screenshot")

            def screen_metadata(self):
                return {"pixel_size": [64, 48], "scale": 1.0}

        mgr = _Mgr()
        frame = fc.captureFrame(scope, mgr, source="fast_step_before", cache=False)
        assert frame is not None
        assert frame.image is raw
        assert mgr.rawCalls == 1 and mgr.screenshotCalls == 0
        assert fc.latestFrame(scope) is None, "cache=False 步骤帧不占 LRU、不落缓存"
        assert frame.pngBytes.startswith(b"\x89PNG"), "仅在访问字节时才惰性编 PNG"

    def testRawFrameCaptureDoesNotEncodePngUntilBytesAccessed(self, monkeypatch):
        scope = SessionScope("t1", "s2")
        raw = _image((32, 24), (1, 2, 3))

        class _Mgr:
            def captureScreenImage(self):
                return raw

            def screen_metadata(self):
                return {"pixel_size": [32, 24], "scale": 1.0}

        saves = []
        origSave = Image.Image.save

        def countingSave(self, fp, format=None, **kwargs):
            saves.append(format)
            return origSave(self, fp, format=format, **kwargs)

        monkeypatch.setattr(Image.Image, "save", countingSave)
        frame = fc.captureFrame(scope, _Mgr(), source="fast_step_before", cache=False)
        assert frame is not None and frame.image is raw
        assert saves == [], "captureFrame(cache=False) 不得在抓帧期编 PNG"
        assert frame.pngBytes.startswith(b"\x89PNG")
        assert saves and saves[-1] == "PNG"


class TestImageDiffAndCrop:
    def testFramesDifferImagesContract(self):
        sameA = _image((100, 100))
        sameB = _image((100, 100))
        changed = _image((100, 100), box=(10, 10, 30, 30))
        otherSize = _image((50, 50))
        assert ef.framesDifferImages(sameA, sameB) is False
        assert ef.framesDifferImages(sameA, changed) is True
        assert ef.framesDifferImages(sameA, otherSize) is True
        assert ef.framesDifferImages(None, sameB) is None
        assert ef.framesDifferImages(b"not-an-image", sameB) is None

    def testCropFrameRegionInMemory(self):
        img = _image((120, 80), (10, 20, 30))
        crop = ef.cropFrameRegion(img, (100, 60, 40, 40))
        assert crop is not None and crop.size == (20, 20)
        assert crop.getpixel((0, 0)) == (10, 20, 30)
        assert ef.cropFrameRegion(b"bad", (0, 0, 10, 10)) is None

    def testCheckStepEffectWithPilFramesAndRegion(self):
        step = SimpleNamespace(action="click", tool="computer_click", params={"x": 50, "y": 50})
        before = _image((200, 200))
        after = _image((200, 200), box=(40, 40, 40, 40), boxColor=(0, 0, 0))
        base = ar.build("global_input", "unverifiable", delivery="foreground", retry="reobserve")
        out = ec.checkStepEffect(step, before, after, base, (0, 0, 100, 100))
        assert out["effect"] == "partial"
        assert out["evidence"] == ["screenshot_diff"]


class TestImageSettle:
    def testWaitForStepSettleAcceptsImagesAndReturnsEarly(self):
        clock = [0.0]
        sleeps = []

        def sleepFn(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        before = _image((200, 200))
        after = _image((200, 200), box=(20, 20, 40, 40))
        result = fc.waitForStepSettle(
            before,
            lambda: after,
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
        )
        assert result is after
        assert sleeps == [0.05]

    def testWaitForFrameStableAcceptsImages(self):
        clock = [0.0]
        sleeps = []

        def sleepFn(seconds):
            sleeps.append(seconds)
            clock[0] += float(seconds)

        image = _image((200, 200))
        result = fc.waitForFrameStable(
            image,
            lambda: image,
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
        )
        assert result is image
        assert sleeps == [], "同一图像即稳定，免固定睡"


class TestStepPipelineInMemory:
    @pytest.mark.asyncio
    async def testFastPlanUsesRawImageFramesWithoutScreenshotOrPngEncode(self, monkeypatch):
        from neurova.computer_use import desktop_authorizer as da
        from neurova.computer_use import step_executor as se
        from neurova.computer_use.fast_batch import FastPlan, FastStep
        from neurova.computer_use.mode_resolver import ComputerUseModeDecision

        monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "on")
        monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "on")
        monkeypatch.setenv("NEUROVA_CU_USER_PRESENCE", "off")
        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
        monkeypatch.setattr("neurova.computer_use.user_activity.lastInputAgeSeconds", lambda **kw: 999.0)
        monkeypatch.setattr("neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Idle")
        monkeypatch.setattr(fc, "settleSeconds", lambda: 0.0)

        class _Auth:
            requires_sandbox = False
            auth_id = "auth-raw"

        step = FastStep(
            index=0, role="anchor", action="click", tool="computer_click",
            params={"x": 50, "y": 50}, action_class="pointer", requires_frame=False,
        )
        plan = FastPlan(frame_id="f-1", anchor=step, followups=(), digest="r" * 12,
                        max_followups=7)
        monkeypatch.setattr(da, "consumeAuthorization", lambda digest, **kw: _Auth())
        monkeypatch.setattr(da, "isIssuedAuthorization", lambda authId: True)
        monkeypatch.setattr(da, "authorizationDigest", lambda authId: plan.digest)

        frames = [
            _image((400, 400)),
            _image((400, 400), box=(20, 20, 80, 80), boxColor=(0, 0, 0)),
        ]

        class _Mgr:
            def __init__(self):
                self.rawCalls = 0
                self.screenshotCalls = 0

            def captureScreenImage(self):
                self.rawCalls += 1
                return frames[min(self.rawCalls - 1, len(frames) - 1)]

            def screenshot(self, region=None, **kwargs):
                self.screenshotCalls += 1
                raise AssertionError("快批步骤帧不得走全屏 PNG screenshot")

            def screen_metadata(self):
                return {"pixel_size": [400, 400], "scale": 1.0}

        mgr = _Mgr()
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: mgr)

        encodeCalls = []
        if hasattr(ef, "encodeRgbPng"):
            origEncode = ef.encodeRgbPng

            def countingEncode(image):
                encodeCalls.append(image.size)
                return origEncode(image)

            monkeypatch.setattr(ef, "encodeRgbPng", countingEncode)

        class _Executor:
            def __init__(self):
                self._builtin_dispatch = {"computer_click": "_execute_computer_click"}

            async def _execute_computer_click(self, params):
                return {
                    "success": True,
                    "action_result": ar.build(
                        "global_input", "unverifiable", delivery="foreground", retry="reobserve",
                    ),
                }

        decision = ComputerUseModeDecision(
            mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
            profile={"model": "m-text", "vision": False},
            fast_actions=("click",), max_followups=7, allow_coords=True,
        )
        out = await se.runFastPlan(_Executor(), plan, decision=decision, tenantId="t1", sessionKey="s1")
        assert out["executed_steps"] == 1
        assert out["anchor"]["action_result"]["effect"] == "partial"
        assert out["anchor"]["action_result"]["evidence"] == ["screenshot_diff"]
        assert mgr.screenshotCalls == 0
        assert mgr.rawCalls == 2, "前帧 + 自适应后帧各一次内存抓取"
        assert encodeCalls == [], "步骤核验全程不编 PNG"
