# -*- coding: utf-8 -*-
"""P0-1/P0-2：屏幕 OCR 文本族 + 验证/备选重试工具。

- screen_ocr：块归一化/阅读顺序/查找（exact/ignore_case/limit）/错误码；
- 工具 handler：read_text/find/assert/wait/click_text/verify/retry_alternative
  （截图、OCR、坐标点击、桌面快照全部经假体注入，不触真桌面）。
"""

import pytest

from neurova.computer_use import screen_ocr
from neurova.tool_layers import computer_ocr_tools
from neurova.tool_layers.tool_executor_impl import ToolExecutor


def _block(text, x, y, w=120, h=30, confidence=0.9):
    return {"text": text, "bbox": [x, y, w, h], "confidence": confidence}


def _frame(blocks, engine="fake"):
    return {
        "success": True,
        "engine": engine,
        "blocks": blocks,
        "text": "\n".join(block["text"] for block in blocks),
        "confidence": 0.9,
        "width": 1000,
        "height": 600,
    }


NEW_OCR_TOOLS = (
    "computer_read_text",
    "computer_find_element",
    "computer_click_text",
    "computer_wait_text",
    "computer_assert_text_present",
    "computer_verify",
    "computer_retry_alternative",
)


class TestRegistration:
    def test_all_tools_registered_on_every_face(self):
        from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
        from neurova.builtin_tools import _BUILTIN_SCHEMAS
        from neurova.tool_layers.computer_tools import (
            _COMPUTER_TOOL_PARAM_KEYS,
            COMPUTER_USE_TOOLS,
        )

        for name in NEW_OCR_TOOLS:
            assert name in COMPUTER_USE_TOOLS
            assert name in _COMPUTER_TOOL_PARAM_KEYS
            assert name in _BUILTIN_SCHEMAS
            assert name in COMPUTER_SCHEMAS
            assert name in ToolExecutor._builtin_dispatch

    def test_ocr_observation_tools_are_read_only(self):
        from neurova.builtin_tools import get_builtin_tool_capability

        for name in ("computer_read_text", "computer_find_element",
                     "computer_wait_text", "computer_assert_text_present",
                     "computer_verify"):
            capability = get_builtin_tool_capability(name)
            assert capability is not None and capability.readOnly is True
        for name in ("computer_click_text", "computer_retry_alternative"):
            capability = get_builtin_tool_capability(name)
            assert capability is not None and capability.readOnly is False


class TestScreenOcrHelpers:
    def test_recognize_normalizes_and_sorts_blocks(self):
        class FakeEngine:
            name = "fake"

            def available(self):
                return True

            def recognize_blocks(self, _png):
                return [
                    _block("second", 10, 100),
                    {"text": "first", "bbox": [20, 10, 100, 20], "confidence": 0.8},
                    {"text": "", "bbox": [0, 0, 10, 10], "confidence": 0.1},
                ]

        out = screen_ocr.recognizeScreen(b"png", engine=FakeEngine())
        assert out["blocks"][0]["text"] == "first"
        assert out["blocks"][1]["text"] == "second"
        assert out["text"] == "first\nsecond"

    def test_recognize_reports_unavailable_and_missing_bbox(self):
        class Unavailable:
            name = "none"

            def available(self):
                return False

        with pytest.raises(screen_ocr.ScreenOcrError) as first:
            screen_ocr.recognizeScreen(b"png", engine=Unavailable())
        assert first.value.code == "ocr_unavailable"

        class NoBlocks:
            name = "old"

            def available(self):
                return True

            def recognize(self, _png):
                return "x", 1.0, "old"

        with pytest.raises(screen_ocr.ScreenOcrError) as second:
            screen_ocr.recognizeScreen(b"png", engine=NoBlocks())
        assert second.value.code == "ocr_blocks_unavailable"

    def test_find_text_exact_and_case_and_limit(self):
        blocks = [
            _block("Save File", 0, 0),
            _block("save as", 0, 40),
            _block("Cancel", 0, 80),
        ]
        assert [m["text"] for m in screen_ocr.findText(blocks, "save")] == ["Save File", "save as"]
        assert screen_ocr.findText(blocks, "save", exact=True) == []
        assert [m["text"] for m in screen_ocr.findText(blocks, "SAVE", ignore_case=False)] == []
        assert len(screen_ocr.findText(blocks, "save", limit=1)) == 1
        assert screen_ocr.blockCenter(blocks[0]) == [60, 15]


class FakeManager:
    def screenshot(self):
        return b"png"

    def click_screenshot_point(self, x, y, button="left"):
        raise AssertionError("should be patched through actions")


class FakeDesktop:
    def list_windows(self):
        return {"windows": [{"title": "Probe Window"}, {"title": "Other"}]}

    def snapshot(self, *args, **kwargs):
        return {
            "success": True,
            "elements": [
                {"role": "button", "name": "OK"},
                {"role": "edit", "name": "Input"},
            ],
        }


@pytest.fixture()
def executor(monkeypatch):
    inst = ToolExecutor.__new__(ToolExecutor)
    manager = FakeManager()
    desktop = FakeDesktop()
    monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: manager)
    monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: desktop)
    monkeypatch.setattr(ToolExecutor, "_invalidateDesktopFrame", lambda self: None)

    events = []

    async def fakeEmit(self, tool_name, params, result, screenshot_base64=None):
        events.append((tool_name, result))

    async def fakeRefresh(self, tool_name, params, result):
        events.append((tool_name, {"refreshed": True}))

    monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
    monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fakeRefresh)

    clicks = []

    def fakeClick(_manager, x, y, button="left"):
        clicks.append((x, y, button))
        return {"success": True, "x": x, "y": y, "button": button}

    monkeypatch.setattr("neurova.computer_use.actions.click_screenshot_point", fakeClick)
    # 轮询测试不走真实 sleep
    async def fastSleep(_delay):
        return None

    monkeypatch.setattr(computer_ocr_tools.asyncio, "sleep", fastSleep)
    return inst, manager, desktop, events, clicks, monkeypatch


def _patchFrames(monkeypatch, frames):
    state = {"index": 0}

    def fakeRecognize(_png, engine=None):
        index = min(state["index"], len(frames) - 1)
        state["index"] += 1
        return frames[index]

    monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", fakeRecognize)


class TestOcrHandlers:
    @pytest.mark.asyncio
    async def test_read_text_find_and_assert(self, executor, monkeypatch):
        inst, _manager, _desktop, _events, _clicks, mp = executor
        frame = _frame([_block("Save File", 10, 20), _block("Cancel", 300, 20)])
        _patchFrames(mp, [frame])

        out = await inst._execute_computer_read_text({})
        assert out["success"] is True and out["block_count"] == 2
        assert out["blocks"][0]["text"] == "Save File"

        out = await inst._execute_computer_find_element({"text": "save", "ignore_case": True})
        assert out["present"] is True and out["matches"][0]["bbox"] == [10, 20, 120, 30]

        out = await inst._execute_computer_assert_text_present({"text": "Cancel", "exact": True})
        assert out["present"] is True

        out = await inst._execute_computer_assert_text_present({"text": "Missing"})
        assert out["present"] is False

    @pytest.mark.asyncio
    async def test_wait_text_matches_after_polling(self, executor, monkeypatch):
        inst, *_rest = executor
        _patchFrames(monkeypatch, [
            _frame([]),
            _frame([_block("Ready", 10, 10)]),
        ])
        out = await inst._execute_computer_wait_text(
            {"text": "Ready", "timeout_ms": 1000, "poll_interval_ms": 100}
        )
        assert out["matched"] is True and out["present"] is True

    @pytest.mark.asyncio
    async def test_wait_text_times_out_honestly(self, executor, monkeypatch):
        inst, *_rest = executor
        _patchFrames(monkeypatch, [_frame([])])
        out = await inst._execute_computer_wait_text(
            {"text": "Never", "timeout_ms": 0}
        )
        assert out["success"] is True and out["matched"] is False
        assert out["wait_timed_out"] is True

    @pytest.mark.asyncio
    async def test_click_text_uses_block_center(self, executor, monkeypatch):
        inst, _manager, _desktop, events, clicks, mp = executor
        _patchFrames(mp, [_frame([_block("Submit", 100, 50, 80, 20)])])
        out = await inst._execute_computer_click_text({"text": "Submit"})
        assert out["success"] is True
        assert clicks == [(140, 60, "left")]
        assert out["action_result"]["route"] == "global_input"
        assert any(name == "computer_click_text" for name, _ in events)

    @pytest.mark.asyncio
    async def test_click_text_missing_is_honest(self, executor, monkeypatch):
        inst, *_rest = executor
        _patchFrames(monkeypatch, [_frame([_block("Other", 0, 0)])])
        out = await inst._execute_computer_click_text({"text": "Missing"})
        assert out["success"] is False and out["code"] == "text_not_found"


class TestVerifyAndRetry:
    @pytest.mark.asyncio
    async def test_verify_mixed_conditions_all_pass(self, executor, monkeypatch):
        inst, *_rest = executor
        _patchFrames(monkeypatch, [_frame([_block("Done", 0, 0)])])
        out = await inst._execute_computer_verify({
            "conditions": [
                {"type": "text_present", "value": "Done"},
                {"type": "window_title_contains", "value": "probe"},
                {"type": "element_present", "role": "button", "name": "OK"},
            ],
            "timeout_ms": 0,
        })
        assert out["success"] is True and out["allPassed"] is True
        assert len(out["conditions"]) == 3

    @pytest.mark.asyncio
    async def test_verify_text_timeout_is_not_pass(self, executor, monkeypatch):
        inst, *_rest = executor
        _patchFrames(monkeypatch, [_frame([_block("Other", 0, 0)])])
        out = await inst._execute_computer_verify({
            "conditions": [{"type": "text_present", "value": "Missing"}],
            "timeout_ms": 0,
        })
        assert out["success"] is True and out["allPassed"] is False
        assert out["timed_out"] is True

    @pytest.mark.asyncio
    async def test_verify_ocr_unavailable_is_not_pass(self, executor, monkeypatch):
        inst, *_rest = executor

        def unavailable(_png, engine=None):
            raise screen_ocr.ScreenOcrError("ocr_unavailable", "no engine")

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", unavailable)
        out = await inst._execute_computer_verify({
            "conditions": [{"type": "text_present", "value": "X"}],
            "timeout_ms": 5000,
        })
        assert out["success"] is True and out["allPassed"] is False
        assert out.get("ocr_unavailable") is True

    @pytest.mark.asyncio
    async def test_retry_alternative_first_pass_wins(self, executor, monkeypatch):
        inst, _manager, _desktop, _events, clicks, mp = executor
        # 1) 第一次 click_text 找不到 WRONG；2) 第二次找到 CLICK；3) 验证 CLICKED
        _patchFrames(mp, [
            _frame([_block("CLICK", 100, 100)]),
            _frame([_block("CLICK", 100, 100)]),
            _frame([_block("CLICKED", 100, 100)]),
        ])
        out = await inst._execute_computer_retry_alternative({
            "attempts": [
                {"tool": "computer_click_text", "params": {"text": "WRONG"}},
                {"tool": "computer_click_text", "params": {"text": "CLICK"}},
            ],
            "success_conditions": [{"type": "text_present", "value": "CLICKED"}],
            "verify_timeout_ms": 0,
        })
        assert out["success"] is True and out["attemptIndex"] == 1
        assert clicks == [(160, 115, "left")]

    @pytest.mark.asyncio
    async def test_retry_alternative_all_fail(self, executor, monkeypatch):
        inst, *_rest = executor
        _patchFrames(monkeypatch, [_frame([_block("Other", 0, 0)])])
        out = await inst._execute_computer_retry_alternative({
            "attempts": [
                {"tool": "computer_click_text", "params": {"text": "A"}},
                {"tool": "computer_click_text", "params": {"text": "B"}},
            ],
        })
        assert out["success"] is False
        assert out["triedAttempts"] == 2
        assert out["code"] == "all_attempts_failed"
