# -*- coding: utf-8 -*-
"""J6 树元数据与 CJK 词元合并。

锁定：
- _element_info 读 RangeValue/Toggle/ExpandCollapse/SelectionItem/AcceleratorKey；
- action 提示按 role+pattern 推导；
- 同线相邻词元合并（CJK 无空格/Latin 有空格），rect 取并集；
- 零面积且非交互/无名的容器默认剔除，可 env 关闭。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.computer_use import desktop_uia


class FakeRect:
    def __init__(self, left, top, right, bottom):
        self.left = left
        self.top = top
        self.right = right
        self.bottom = bottom


class FakeCtrl:
    def __init__(self, *, role="SliderControl", name="文本大小", rect=(0, 0, 100, 20)):
        self.ControlTypeName = role
        self.Name = name
        self.BoundingRectangle = FakeRect(rect[0], rect[1], rect[2], rect[3])
        self.IsEnabled = True
        self.HasKeyboardFocus = False
        self.NativeWindowHandle = 0

    def GetRuntimeId(self):
        return [1, 2]

    def GetRangeValuePattern(self):
        return SimpleNamespace(Value=150, Minimum=100, Maximum=225)

    def GetTogglePattern(self):
        return SimpleNamespace(ToggleState=1)

    def GetExpandCollapsePattern(self):
        return SimpleNamespace(ExpandCollapseState=1)

    def GetSelectionItemPattern(self):
        return SimpleNamespace(IsSelected=True)

    def GetAcceleratorKey(self):
        return "Alt+T"


def test_element_info_reads_pattern_states():
    backend = desktop_uia.UiautomationBackend()
    element = backend._element_info(FakeCtrl())
    assert element["range"] == {"min": 100, "max": 225, "value": 150}
    assert element["toggle"] == "on"
    assert element["expand"] == "expanded"
    assert element["selected"] is True
    assert element["shortcut"] == "Alt+T"
    assert element["action"] == "slide"


def test_action_hint_prefers_fill_and_toggle():
    backend = desktop_uia.UiautomationBackend()
    assert backend._actionHint("edit", {"settable": True}) == "fill"
    assert backend._actionHint("checkbox", {"togglable": True}) == "toggle"
    assert backend._actionHint("button", {"invokable": True}) == "click"


def test_merge_word_nodes_cjk_and_latin():
    cjk = [
        {"role": "text", "name": "新", "rect": (0, 0, 10, 16), "runtime_id": "1"},
        {"role": "text", "name": "建", "rect": (10, 0, 20, 16), "runtime_id": "2"},
        {"role": "text", "name": "任务", "rect": (20, 0, 40, 16), "runtime_id": "3"},
    ]
    merged = desktop_uia._mergeWordNodes(cjk)
    assert len(merged) == 1
    assert merged[0]["name"] == "新建任务"
    assert merged[0]["rect"] == (0, 0, 60, 16)

    latin = [
        {"role": "text", "name": "New", "rect": (0, 0, 30, 16), "runtime_id": "1"},
        {"role": "text", "name": "Task", "rect": (32, 0, 60, 16), "runtime_id": "2"},
    ]
    merged_latin = desktop_uia._mergeWordNodes(latin)
    assert len(merged_latin) == 1
    assert merged_latin[0]["name"] == "New Task"


def test_zero_area_filter_drops_decorative_container(monkeypatch):
    monkeypatch.delenv("NEUROVA_CU_TREE_AREA_FILTER", raising=False)
    decorative = {"role": "pane", "name": "", "rect": (0, 0, 0, 0),
                  "invokable": False, "settable": False, "togglable": False,
                  "expandable": False, "legacy_default": False}
    interactive = dict(decorative, role="button", name="确定",
                       rect=(0, 0, 0, 0), invokable=True)
    assert desktop_uia._keepTreeNode(decorative) is False
    assert desktop_uia._keepTreeNode(interactive) is True

    monkeypatch.setenv("NEUROVA_CU_TREE_AREA_FILTER", "off")
    assert desktop_uia._keepTreeNode(decorative) is True
