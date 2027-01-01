# -*- coding: utf-8 -*-
"""OCR 回读残余根修：UIA 值换行归一 + 焦点文本兜底。

真实记事本（RichEditD2DPT）读回值使用 `\r` 换行，而动作文本常为 `\n`；
旧 `probeEditableReadback` 直接 `text in afterValue`，多行命中失败后落到
~2.7s/次 OCR 兜底。本文件先红后绿钉住：
- CRLF/CR 与 LF 归一后比较命中 `value_readback`（不触发 OCR）；
- 焦点可编辑读不到值时，经后端 `getFocusedText` 兜底（口令控件不读）；
- 归一后仍不匹配时如实返回 []。
"""
from __future__ import annotations

from types import SimpleNamespace

from neurova.computer_use import effect_check as ec


def _step(action="type", text="hello"):
    return SimpleNamespace(
        action=action,
        tool="computer_type" if action == "type" else "computer_paste",
        params={"text": text},
    )


class TestEditableReadbackNormalization:
    def testCrlfAfterValueMatchesLfTarget(self, monkeypatch):
        monkeypatch.setattr(ec, "readFocusedEditableValue", lambda: "line one\r\nline two")
        assert ec.probeEditableReadback(_step(text="line one\nline two")) == ["value_readback"]

    def testCarriageReturnAfterValueMatchesLfTarget(self, monkeypatch):
        monkeypatch.setattr(ec, "readFocusedEditableValue", lambda: "UIA READ TEST\rhello world")
        assert ec.probeEditableReadback(_step(text="UIA READ TEST\nhello world")) == [
            "value_readback"
        ]

    def testStaleBeforeValueStillRejectedAfterNormalization(self, monkeypatch):
        monkeypatch.setattr(ec, "readFocusedEditableValue", lambda: "alpha\r\nbeta")
        assert ec.probeEditableReadback(
            _step(text="alpha\nbeta"), beforeValue="alpha\r\nbeta"
        ) == []

    def testNonMatchingAfterValueReturnsEmpty(self, monkeypatch):
        monkeypatch.setattr(ec, "readFocusedEditableValue", lambda: "something else")
        assert ec.probeEditableReadback(_step(text="target text")) == []


class TestFocusedTextFallback:
    def testReadFocusedEditableValueFallsBackToFocusedText(self, monkeypatch):
        class FakeBackend:
            def get_focused_editable(self):
                return None

            def getFocusedText(self):
                return "fallback\r\ntext"

        class FakeManager:
            _backend = FakeBackend()

        monkeypatch.setattr(
            "neurova.computer_use.desktop_uia.get_desktop_uia_manager",
            lambda: FakeManager(),
        )
        assert ec.readFocusedEditableValue() == "fallback\r\ntext"

    def testFocusedEditableValueWinsWithoutFallbackCall(self, monkeypatch):
        calls = {"fallback": 0}

        class FakeBackend:
            def get_focused_editable(self):
                return {"value": "primary"}

            def getFocusedText(self):
                calls["fallback"] += 1
                return "fallback"

        class FakeManager:
            _backend = FakeBackend()

        monkeypatch.setattr(
            "neurova.computer_use.desktop_uia.get_desktop_uia_manager",
            lambda: FakeManager(),
        )
        assert ec.readFocusedEditableValue() == "primary"
        assert calls["fallback"] == 0


class TestUiaFocusedTextBackend:
    def testGetFocusedTextUsesValuePattern(self, monkeypatch):
        from neurova.computer_use import desktop_uia as du

        class FakeControl:
            IsPassword = False

            def GetValuePattern(self):
                return SimpleNamespace(Value="value-pattern-text")

        fakeAuto = SimpleNamespace(GetFocusedControl=lambda: FakeControl())
        monkeypatch.setitem(__import__("sys").modules, "uiautomation", fakeAuto)
        monkeypatch.setattr(du, "ensureComApartment", lambda: None)
        backend = du.UiautomationBackend.__new__(du.UiautomationBackend)
        assert backend.getFocusedText() == "value-pattern-text"

    def testGetFocusedTextFallsBackToTextPattern(self, monkeypatch):
        from neurova.computer_use import desktop_uia as du

        class FakeControl:
            IsPassword = False

            def GetValuePattern(self):
                raise RuntimeError("no value pattern")

            def GetTextPattern(self):
                return SimpleNamespace(
                    DocumentRange=SimpleNamespace(GetText=lambda _limit: "text-pattern-text")
                )

        fakeAuto = SimpleNamespace(GetFocusedControl=lambda: FakeControl())
        monkeypatch.setitem(__import__("sys").modules, "uiautomation", fakeAuto)
        monkeypatch.setattr(du, "ensureComApartment", lambda: None)
        backend = du.UiautomationBackend.__new__(du.UiautomationBackend)
        assert backend.getFocusedText() == "text-pattern-text"

    def testGetFocusedTextRefusesPasswordControl(self, monkeypatch):
        from neurova.computer_use import desktop_uia as du

        class FakeControl:
            IsPassword = True

            def GetValuePattern(self):
                return SimpleNamespace(Value="secret")

        fakeAuto = SimpleNamespace(GetFocusedControl=lambda: FakeControl())
        monkeypatch.setitem(__import__("sys").modules, "uiautomation", fakeAuto)
        monkeypatch.setattr(du, "ensureComApartment", lambda: None)
        backend = du.UiautomationBackend.__new__(du.UiautomationBackend)
        assert backend.getFocusedText() is None
