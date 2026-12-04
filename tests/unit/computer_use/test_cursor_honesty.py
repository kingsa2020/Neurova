# -*- coding: utf-8 -*-
"""J2 光标定位诚实化：SetCursorPos 失败不得继续点击/键入。

契约：
- `global_click` 先校验光标定位；失败回 `cursor_unavailable`，不调用 pyautogui；
- `set_value` 的全局键入兜底失败时不得再报 success=True；
- 拒绝码进封闭词表 + retry=never（提权/安全桌面需用户介入）。
"""
from __future__ import annotations

import pytest

from neurova.computer_use import desktop_uia
from tests.unit.computer_use.test_desktop_uia import FakeUIABackend, make_element


@pytest.fixture()
def global_input_on(monkeypatch):
    monkeypatch.setenv("NEUROVA_ALLOW_GLOBAL_INPUT", "1")
    yield


def test_cursor_failure_refuses_without_click(global_input_on):
    backend = FakeUIABackend(
        elements=[make_element(invokable=False, togglable=False,
                               expandable=False, legacy_default=False)]
    )
    backend.post_click_ok = False
    click_calls = []

    def fail_cursor(element, button):
        backend.last_input_error = "cursor_unavailable"
        return False

    backend.global_click = fail_cursor
    mgr = desktop_uia.DesktopUIAManager(backend=backend)
    mgr.snapshot()
    result = mgr.click_element(index=0)

    assert result["success"] is False
    assert result["action_result"]["effect"] == "refused"
    assert result["action_result"]["refusal_code"] == "cursor_unavailable"
    assert result["action_result"]["retry"] == "never"
    assert click_calls == []


def test_set_value_global_type_failure_not_reported_success(global_input_on):
    backend = FakeUIABackend(
        elements=[make_element(settable=False, invokable=False, togglable=False,
                               expandable=False, legacy_default=False)]
    )

    def fail_type(value):
        backend.last_input_error = "cursor_unavailable"
        return False

    backend.global_type = fail_type
    mgr = desktop_uia.DesktopUIAManager(backend=backend)
    mgr.snapshot()
    result = mgr.set_value("abc", index=0)

    assert result["success"] is False
    assert result["action_result"]["refusal_code"] == "cursor_unavailable"


def test_real_backend_position_cursor_failure(monkeypatch):
    """真后端：_positionCursor 失败 → last_input_error 置 cursor_unavailable。"""
    backend = desktop_uia.UiautomationBackend()
    monkeypatch.setattr(
        desktop_uia, "_positionCursor", lambda x, y: (False, "SetCursorPos denied")
    )
    called = []
    monkeypatch.setattr("pyautogui.click", lambda *a, **k: called.append((a, k)))
    ok = backend.global_click({"rect": (10, 10, 20, 20)}, "left")
    assert ok is False
    assert backend.last_input_error == "cursor_unavailable"
    assert called == []
