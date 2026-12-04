# -*- coding: utf-8 -*-
"""A3（reference_ag 加固批）：computer_wait 桌面像素条件等待。

验收（计划 §2 A3）：
- `changed`：基帧与当前帧差分出现 True → matched（"画面终于变了"）；
- `stable`：连续 stableMs 相邻采样差分全 False → matched（"画面稳定了"）；
- 差分 None（解码失败/缺帧）诚实处理：changed 不判 matched、stable 中断
  当前稳定段并计数 unverified_intervals——不把不可判定当稳定；
- matched 与超时**都签发新帧**（wait 终帧即新观测帧）；
- region 裁剪：区域外变化不触发 changed；
- 参数钳制：timeoutMs≤25000、pollIntervalMs 上限 1000 下限 50；
- 工具注册完整性：schema/分派表/归一化表/工具名册四处对账。
"""

import pytest
from PIL import Image
import io as _io

from neurova.computer_use.screen_wait import waitOnScreen


def _png(color, size=(64, 48)):
    img = Image.new("RGB", size, color)
    buf = _io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


RED = _png((200, 30, 30))
BLUE = _png((30, 60, 200))
GREEN = _png((40, 180, 60))


class TestChangedCondition:
    def test_changed_on_first_difference(self):
        frames = [RED, RED, BLUE]
        out = waitOnScreen(
            screenshotFn=lambda: frames.pop(0) if len(frames) > 1 else frames[0] if frames else None,
            condition="changed",
            pollIntervalMs=10, sleepFn=lambda _: None,
        )
        # 首帧 RED 为基帧；第三次采样 BLUE → diff True
        assert out["matched"] is True, out
        assert out["condition"] == "changed"

    def test_changed_timeout_keeps_going(self):
        frames = [RED] * 50
        idx = {"i": 0}

        def shot():
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return frames[i]

        out = waitOnScreen(
            screenshotFn=shot, condition="changed",
            timeoutMs=200, pollIntervalMs=50,
            sleepFn=lambda _: None,
        )
        assert out["matched"] is False and out.get("wait_timed_out") is True, out


class TestStableCondition:
    def test_stable_after_quiet_window(self):
        frames = [RED, RED, RED, RED, RED]
        idx = {"i": 0}

        def shot():
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return frames[i]

        out = waitOnScreen(
            screenshotFn=shot, condition="stable",
            stableMs=100, pollIntervalMs=50,
            sleepFn=lambda _: None,
        )
        assert out["matched"] is True, out
        assert out["condition"] == "stable"

    def test_change_resets_stable_streak(self):
        # 序列：RED 稳两拍 → BLUE（变化，断 streak）→ RED 稳两拍
        frames = [RED, RED, BLUE, RED, RED, RED, RED]
        idx = {"i": 0}

        def shot():
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return frames[i]

        clock = {"t": 0.0}

        def sleep(s):
            clock["t"] += s

        out = waitOnScreen(
            screenshotFn=shot, condition="stable",
            stableMs=100, pollIntervalMs=50,
            sleepFn=sleep, nowFn=lambda: clock["t"],
        )
        assert out["matched"] is True, out

    def test_none_frames_never_match(self):
        """全 None 流：changed 不 matched；stable 也不 matched（诚实）。"""
        idx = {"i": 0}

        def shot():
            idx["i"] += 1
            return None

        out_c = waitOnScreen(screenshotFn=shot, condition="changed",
                             timeoutMs=150, pollIntervalMs=50, sleepFn=lambda _: None)
        assert out_c["matched"] is False
        idx["i"] = 0
        out_s = waitOnScreen(screenshotFn=shot, condition="stable",
                             timeoutMs=150, pollIntervalMs=50, sleepFn=lambda _: None)
        assert out_s["matched"] is False
        assert out_s.get("unverified_intervals", 0) >= 1, out_s


class TestRegion:
    def test_region_ignores_outside_change(self):
        """全屏从 RED→BLUE，但 region 指向的左上角区域在两张图里同色。"""
        # 构造：32×48 左半 RED、右半 BLUE 的两张图，区域只看左上角（静止）
        def dual(left, right):
            img = Image.new("RGB", (64, 48), left)
            for x in range(32, 64):
                for y in range(48):
                    img.putpixel((x, y), right)
            buf = _io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()

        frames = [dual((200, 30, 30), (10, 10, 10)), dual((200, 30, 30), (240, 240, 240))]
        idx = {"i": 0}

        def shot():
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return frames[i]

        out = waitOnScreen(screenshotFn=shot, condition="changed",
                           region=(0, 0, 30, 40), timeoutMs=150, pollIntervalMs=50,
                           sleepFn=lambda _: None)
        assert out["matched"] is False, out

    def test_region_triggers_on_inside_change(self):
        def dual(left, right):
            img = Image.new("RGB", (64, 48), left)
            for x in range(32, 64):
                for y in range(48):
                    img.putpixel((x, y), right)
            buf = _io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()

        frames = [dual((10, 10, 10), (10, 10, 10)), dual((200, 30, 30), (10, 10, 10))]
        idx = {"i": 0}

        def shot():
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return frames[i]

        out = waitOnScreen(screenshotFn=shot, condition="changed",
                           region=(0, 0, 30, 40), timeoutMs=150, pollIntervalMs=50,
                           sleepFn=lambda _: None)
        assert out["matched"] is True, out


class TestClampAndContract:
    def test_timeout_clamped(self):
        """注入假钟快进：钳制上限生效（真实钟 25s 会拖死测试，故用注入钟）。"""
        clock = {"t": 0.0}

        def sleep(_s):
            clock["t"] += 1.0

        out = waitOnScreen(screenshotFn=lambda: RED, condition="changed",
                           timeoutMs=999_999, pollIntervalMs=50,
                           sleepFn=sleep, nowFn=lambda: clock["t"])
        assert out["matched"] is False and out.get("wait_timed_out") is True
        # 假钟每轮 +1s：若未钳制到 25000ms，耗时轮数会远超 25 轮
        assert clock["t"] <= 26.0, clock["t"]

    def test_invalid_condition_rejected(self):
        with pytest.raises(ValueError):
            waitOnScreen(screenshotFn=lambda: RED, condition="maybe",
                         sleepFn=lambda _: None)

    def test_first_frame_missing_reports_unverifiable(self):
        """首帧就 None：无基帧，直接 timeout（不编造 matched）。"""
        out = waitOnScreen(screenshotFn=lambda: None, condition="changed",
                           timeoutMs=100, pollIntervalMs=50, sleepFn=lambda _: None)
        assert out["matched"] is False and out.get("unverified_intervals", 0) >= 1


class TestImmediateTimeoutFinalFrame:
    """审计 2026-12-03 P1-01：首轮即超时时 final_png 不得引用未赋值的 cur。

    timeoutMs 经 int() 归一后为 0（负值、0<timeout<1 的浮点都落这一档），
    循环第一轮就进入超时分支；旧实现里 cur 只在第一次 sleep 之后赋值，
    于是 direct 调用 UnboundLocalError，工具面得到未捕获异常而不是
    "超时未匹配"的诚实结果。
    """

    def test_negative_timeout_returns_timeout_not_crash(self):
        out = waitOnScreen(screenshotFn=lambda: RED, condition="changed",
                           timeoutMs=-1, pollIntervalMs=50, sleepFn=lambda _: None)
        assert out["matched"] is False and out.get("wait_timed_out") is True, out
        assert out["final_png"] == RED

    def test_sub_millisecond_timeout_returns_timeout_not_crash(self):
        out = waitOnScreen(screenshotFn=lambda: RED, condition="changed",
                           timeoutMs=0.4, pollIntervalMs=50, sleepFn=lambda _: None)
        assert out["matched"] is False and out.get("wait_timed_out") is True, out
        assert out["final_png"] == RED


class TestToolRegistration:
    def test_tool_registered_everywhere(self):
        from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
        from neurova.builtin_tools import _BUILTIN_SCHEMAS
        from neurova.tool_layers.computer_tools import (
            _COMPUTER_TOOL_PARAM_KEYS,
            COMPUTER_USE_TOOLS,
        )
        from neurova.tool_layers.tool_executor_impl import ToolExecutor

        assert "computer_wait" in COMPUTER_USE_TOOLS
        assert "computer_wait" in _COMPUTER_TOOL_PARAM_KEYS
        assert set(_COMPUTER_TOOL_PARAM_KEYS["computer_wait"]) == {
            "condition", "stable_ms", "timeout_ms", "region", "poll_interval_ms"}
        assert "computer_wait" in _BUILTIN_SCHEMAS
        assert "computer_wait" in COMPUTER_SCHEMAS
        assert "computer_wait" in ToolExecutor._builtin_dispatch
        schema = COMPUTER_SCHEMAS["computer_wait"]["parameters"]
        assert schema["properties"]["condition"]["enum"] == ["changed", "stable"]

    def test_wait_is_observation_not_write(self):
        """wait 是观察类：不得进前台租约/变异工具名单（与 screenshot 同纪律）。"""
        from neurova.computer_use import foregroundDesktopTools

        assert "computer_wait" not in foregroundDesktopTools()
