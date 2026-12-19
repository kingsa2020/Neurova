# -*- coding: utf-8 -*-
"""B3 · 执行前只读探针 computer_probe：聚合事实、具名 blockers、三面与回滚。

验收：假 manager/窗口/能力四态；无副作用（不动输入，仅按需只读截图/快照）；
参数白名单与 include 封闭枚举；只读声明投影（四档放行）；三面一致；
`NEUROVA_CU_PROBE=off` 执行拒绝 + 工具面隐藏；描述 EvalCase 在册。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
from neurova.builtin_tools import (
    _BUILTIN_SCHEMAS,
    _NON_REPRODUCIBLE_TOOLS,
    get_builtin_tool_capability,
)
from neurova.computer_use import capability_state as cs
from neurova.computer_use import mode_exposure
from neurova.computer_use import mode_resolver as mr
from neurova.computer_use import probe as probe_mod
from neurova.computer_use import runtime_policy as rp
from neurova.computer_use.action_result import REFUSAL_CODES
from neurova.skills.permissions import tool_category
from neurova.tool_executor import COMPUTER_USE_TOOLS, ToolExecutor, computerActionRefreshTools
from neurova.tool_layers.computer_insight_tools import ComputerInsightToolsMixin
from neurova.tool_layers.computer_tools import (
    _COMPUTER_TOOL_PARAM_KEYS,
    normalize_computer_params,
)


def _caps(screenshot="available", input_="available", uia="available", vision="unknown"):
    states = {
        "screenshot": screenshot,
        "input": input_,
        "uia": uia,
        "aria": "not-configured",
        "camofox": "not-configured",
        "vision": vision,
        "som": "available",
    }
    return {
        axis: {
            "state": state,
            "owner": "agent" if state == "available" else "host",
            "reason": f"{axis} is {state}",
        }
        for axis, state in states.items()
    }


class _FakeManager:
    def __init__(self, png=b"png-bytes"):
        self.calls = []
        self._png = png

    def screenshot(self, *args, **kwargs):
        self.calls.append(("screenshot", args, kwargs))
        return self._png


class _FakeUia:
    def __init__(self, rows=None, elements=None):
        self.rows = rows or []
        self.elements = elements or []
        self.calls = []

    def list_windows(self, limit=50):
        self.calls.append(("list_windows", limit))
        return {"success": True, "count": len(self.rows), "windows": list(self.rows)}

    def snapshot(self, window_title=None, max_nodes=300, max_depth=20, **kwargs):
        self.calls.append(("snapshot", window_title, max_nodes, max_depth))
        return {"success": True, "elements": list(self.elements)}


class _ProbeExec(ComputerInsightToolsMixin):
    def __init__(self, uia):
        self._uia = uia
        self.events = []

    def _desktop_uia(self):
        return self._uia

    async def _emit_computer_event(self, tool_name, params, result, **kwargs):
        self.events.append((tool_name, params, result))


def _wire(monkeypatch, *, caps=None, uia=None, manager=None, fg="Notepad"):
    fakeCaps = caps if caps is not None else _caps()
    calls = {"probeAll": 0}

    def fakeProbeAll(**kwargs):
        calls["probeAll"] += 1
        return fakeCaps

    monkeypatch.setattr(cs, "probeAll", fakeProbeAll)
    monkeypatch.setattr(
        "neurova.computer_use.get_computer_use_manager",
        lambda *a, **k: manager if manager is not None else _FakeManager(),
    )
    monkeypatch.setattr(
        "neurova.computer_use.user_activity.foregroundWindowTitle",
        lambda: fg,
    )
    return calls


class TestProbeHelpers:
    def test_includeClosedVocabulary(self):
        assert probe_mod.validateInclude(None) == (None, None)
        assert probe_mod.validateInclude(["windows", "windows", "matches"]) == (
            ["windows", "matches"], None
        )
        assert probe_mod.validateInclude("windows")[0] is None
        assert "越界" in probe_mod.validateInclude(["bogus"])[1]

    def test_compactWindowsFiltersAndLimits(self):
        rows = [
            {"title": "doc.txt - Notepad", "hwnd": 1, "pid": 10, "class_name": "Notepad",
             "kind": "window", "rect": {}, "focused": True, "_control": object()},
            {"title": "Chrome", "hwnd": 2, "pid": 20, "class_name": "Chrome_WidgetWin_1",
             "kind": "window", "rect": {}},
            {"title": "Report - Excel", "hwnd": 3, "pid": 30, "class_name": "XLMAIN",
             "kind": "window", "rect": {}},
        ]
        out = probe_mod.compactWindows(rows, app="note")
        assert len(out) == 1 and out[0]["hwnd"] == 1
        assert "_control" not in out[0]
        out2 = probe_mod.compactWindows(rows, windowTitle="excel")
        assert [row["hwnd"] for row in out2] == [3]
        assert len(probe_mod.compactWindows(rows, limit=2)) == 2

    def test_foregroundFromWindows(self):
        rows = [
            {"title": "Notepad", "hwnd": 1, "pid": 10, "focused": True},
            {"title": "Other", "hwnd": 2, "pid": 20, "focused": False},
        ]
        fg = probe_mod.foregroundFromWindows(rows, "Notepad")
        assert fg["matched"] is True and fg["hwnd"] == 1 and fg["focused"] is True
        fg2 = probe_mod.foregroundFromWindows(rows, "Chrome")
        assert fg2["title"] == "Chrome" and fg2["hwnd"] == 1  # focused 优先
        empty = probe_mod.foregroundFromWindows([], "Missing")
        assert empty["matched"] is False and empty["hwnd"] is None

    def test_deriveBlockersOnlyNamedFacts(self):
        caps = _caps(screenshot="configured-unreachable", uia="not-configured")
        blockers = probe_mod.deriveBlockers(
            caps, windowsOk=True, windows=[], app="notepad", windowTitle="doc",
        )
        codes = [item["code"] for item in blockers]
        assert "screenshot_configured_unreachable" in codes
        assert "uia_not_configured" in codes
        assert "app_window_not_found" in codes and "window_not_found" in codes
        assert all(set(item) == {"code", "reason", "source"} for item in blockers)
        assert "available" not in " ".join(codes)
        assert "infeasible" not in str(blockers).lower()

    def test_deriveBlockersTargetNoMatchesOnlyWhenEvidenceSucceeded(self):
        caps = _caps()
        zero = {
            "text": "SAVE", "methods": {
                "uia": {"ok": True, "count": 0, "error": ""},
                "ocr": {"ok": True, "count": 0, "error": ""},
            },
        }
        codes = [
            b["code"] for b in probe_mod.deriveBlockers(
                caps, windowsOk=True, windows=[], targetMatches=zero,
            )
        ]
        assert "target_not_found" in codes
        unavailable = {
            "text": "SAVE", "methods": {
                "uia": {"ok": False, "count": None, "error": "x"},
                "ocr": {"ok": False, "count": None, "error": "y"},
            },
        }
        codes2 = [
            b["code"] for b in probe_mod.deriveBlockers(
                caps, windowsOk=True, windows=[], targetMatches=unavailable,
            )
        ]
        assert "target_not_found" not in codes2


class TestProbeExecution:
    @pytest.mark.asyncio
    async def test_readonlyAggregationReturnsSevenAxesWindowsForeground(self, monkeypatch):
        rows = [
            {"title": "doc.txt - Notepad", "hwnd": 1, "pid": 10, "class_name": "Notepad",
             "kind": "window", "rect": {"x": 0, "y": 0, "w": 100, "h": 100}, "focused": True},
            {"title": "Chrome", "hwnd": 2, "pid": 20, "class_name": "Chrome_WidgetWin_1",
             "kind": "window", "rect": {}},
        ]
        uia = _FakeUia(rows=rows)
        manager = _FakeManager()
        calls = _wire(monkeypatch, uia=uia, manager=manager, fg="doc.txt - Notepad")
        inst = _ProbeExec(uia)
        out = await inst._execute_computer_probe({})
        assert out["success"] is True
        assert set(out["capabilities"]) == set(cs.CAPABILITY_NAMES)  # 7 轴
        assert len(out["capabilities"]) == 7
        assert [row["hwnd"] for row in out["windows"]] == [1, 2]
        assert out["foreground"]["title"] == "doc.txt - Notepad"
        assert out["foreground"]["hwnd"] == 1 and out["foreground"]["focused"] is True
        assert "targetMatches" not in out
        codes = {b["code"] for b in out["blockers"]}
        assert "aria_not_configured" in codes and "camofox_not_configured" in codes
        assert "vision_unknown" in codes
        assert "infeasible" not in out
        assert calls["probeAll"] == 1
        assert manager.calls == [], "无 target_text 时不得截图（无副作用）"
        assert [c[0] for c in uia.calls] == ["list_windows"]
        assert inst.events and inst.events[0][0] == "computer_probe"
        assert inst.events[0][2]["success"] is True

    @pytest.mark.asyncio
    async def test_filtersAndMissingWindowBlocker(self, monkeypatch):
        rows = [{"title": "doc.txt - Notepad", "hwnd": 1, "pid": 10,
                 "class_name": "Notepad", "kind": "window", "focused": True}]
        uia = _FakeUia(rows=rows)
        _wire(monkeypatch, uia=uia)
        inst = _ProbeExec(uia)
        out = await inst._execute_computer_probe({"app": "notepad"})
        assert [row["hwnd"] for row in out["windows"]] == [1]
        out2 = await inst._execute_computer_probe({"window_title": "NoSuchWindow"})
        assert out2["windows"] == []
        assert any(b["code"] == "window_not_found" for b in out2["blockers"])

    @pytest.mark.asyncio
    async def test_targetTextMatchesUiaAndOcrCounts(self, monkeypatch):
        rows = [{"title": "doc.txt - Notepad", "hwnd": 1, "pid": 10,
                 "class_name": "Notepad", "kind": "window", "focused": True}]
        uia = _FakeUia(
            rows=rows,
            elements=[{"name": "Save", "role": "button"},
                      {"name": "Save As", "role": "menuitem"},
                      {"name": "Cancel", "role": "button"}],
        )
        manager = _FakeManager(png=b"png")
        _wire(monkeypatch, uia=uia, manager=manager)

        class _Ocr:
            @staticmethod
            def recognizeScreen(png):
                return {"success": True, "blocks": [
                    {"text": "Save", "bbox": [0, 0, 10, 10], "confidence": 0.9},
                    {"text": "Hello", "bbox": [0, 20, 10, 10], "confidence": 0.9},
                ]}

            @staticmethod
            def findText(blocks, text, **kwargs):
                return [b for b in blocks if text.casefold() in b["text"].casefold()]

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", _Ocr.recognizeScreen)
        monkeypatch.setattr("neurova.computer_use.screen_ocr.findText", _Ocr.findText)
        inst = _ProbeExec(uia)
        out = await inst._execute_computer_probe({"target_text": "Save"})
        tm = out["targetMatches"]
        assert tm["text"] == "Save"
        assert tm["methods"]["uia"] == {"ok": True, "count": 2, "error": ""}
        assert tm["methods"]["ocr"] == {"ok": True, "count": 1, "error": ""}
        assert tm["count"] == 3
        assert not any(b["code"] == "target_not_found" for b in out["blockers"])
        assert manager.calls and manager.calls[0][0] == "screenshot"

    @pytest.mark.asyncio
    async def test_targetTextZeroMatchesAddsBlockerAndOcrFailureNamed(self, monkeypatch):
        rows = [{"title": "doc.txt - Notepad", "hwnd": 1, "pid": 10,
                 "class_name": "Notepad", "kind": "window", "focused": True}]
        uia = _FakeUia(rows=rows, elements=[{"name": "Cancel", "role": "button"}])
        _wire(monkeypatch, uia=uia)
        monkeypatch.setattr(
            "neurova.computer_use.screen_ocr.recognizeScreen",
            lambda png: {"success": True, "blocks": []},
        )
        monkeypatch.setattr(
            "neurova.computer_use.screen_ocr.findText", lambda blocks, text, **kw: []
        )
        inst = _ProbeExec(uia)
        out = await inst._execute_computer_probe({"target_text": "SAVE"})
        assert out["targetMatches"]["count"] == 0
        assert any(b["code"] == "target_not_found" for b in out["blockers"])

        def boom(png):
            raise RuntimeError("ocr_down")

        monkeypatch.setattr(
            "neurova.computer_use.screen_ocr.recognizeScreen", boom
        )
        out2 = await inst._execute_computer_probe({"target_text": "SAVE"})
        assert out2["targetMatches"]["methods"]["ocr"]["ok"] is False
        assert "ocr_down" in out2["targetMatches"]["methods"]["ocr"]["error"]

    @pytest.mark.asyncio
    async def test_includeSelectsSectionsAndRejectsUnknown(self, monkeypatch):
        rows = [{"title": "Notepad", "hwnd": 1, "pid": 10, "class_name": "Notepad",
                 "kind": "window", "focused": True}]
        uia = _FakeUia(rows=rows)
        _wire(monkeypatch, uia=uia)
        inst = _ProbeExec(uia)
        out = await inst._execute_computer_probe({"include": ["windows"]})
        assert "windows" in out and "capabilities" not in out
        assert "foreground" not in out and "targetMatches" not in out
        assert "blockers" in out
        bad = await inst._execute_computer_probe({"include": ["bogus"]})
        assert bad["success"] is False and bad["code"] == "missing_params"
        bad2 = await inst._execute_computer_probe({"include": "windows"})
        assert bad2["success"] is False and bad2["code"] == "missing_params"

    @pytest.mark.asyncio
    async def test_envOffRefusesBeforeProbing(self, monkeypatch):
        monkeypatch.setenv("NEUROVA_CU_PROBE", "off")
        uia = _FakeUia()
        calls = _wire(monkeypatch, uia=uia)
        inst = _ProbeExec(uia)
        out = await inst._execute_computer_probe({})
        assert out["success"] is False
        assert out["code"] == "unsupported_method"
        assert out["action_result"]["effect"] == "refused"
        assert out["action_result"]["refusal_code"] == "unsupported_method"
        assert calls["probeAll"] == 0 and uia.calls == []
        assert inst.events and inst.events[0][2]["success"] is False


class TestProbeDeclarationsAndRollback:
    def test_registeredInThreeFaces(self):
        assert "computer_probe" in COMPUTER_SCHEMAS
        assert "computer_probe" in _BUILTIN_SCHEMAS
        assert "computer_probe" in COMPUTER_USE_TOOLS
        assert _COMPUTER_TOOL_PARAM_KEYS["computer_probe"] == frozenset(
            {"app", "window_title", "target_text", "include"}
        )
        assert ToolExecutor._builtin_dispatch["computer_probe"] == "_execute_computer_probe"
        assert hasattr(ToolExecutor, "_execute_computer_probe")

    def test_readonlyDeclarationAndPolicyProjection(self):
        cap = get_builtin_tool_capability("computer_probe")
        assert cap is not None
        assert cap.readOnly is True
        assert cap.concurrentSafe is False
        assert {getattr(s, "value", str(s)) for s in cap.writeScopes} == {"shared"}
        schema = _BUILTIN_SCHEMAS["computer_probe"]
        assert schema.get("interactive_desktop") is not True
        assert "computer_probe" in rp.desktopReadOnlyTools()
        assert rp.classify_risk("computer_probe") == "low"
        for mode in ("full", "sandbox", "review", "auto"):
            assert rp.decide_desktop(mode, "computer_probe")["action"] == "proceed"
        assert "computer_probe" not in computerActionRefreshTools()
        assert "computer_probe" not in _NON_REPRODUCIBLE_TOOLS
        assert tool_category("computer_probe") == "system"

    def test_paramWhitelistRejectsUnknownKeys(self):
        cleaned = normalize_computer_params(
            "computer_probe", {"app": "x", "window_title": "y", "target_text": "z",
                               "include": ["windows"]}
        )
        assert cleaned == {"app": "x", "window_title": "y", "target_text": "z",
                           "include": ["windows"]}
        with pytest.raises(ValueError):
            normalize_computer_params("computer_probe", {"bogus": 1})

    def test_envOffHidesFromModelToolFace(self, monkeypatch):
        decision = mr.ComputerUseModeDecision(
            mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
            profile={"model": "m", "vision": True}, fast_actions=("click",),
            max_followups=7, allow_coords=True,
        )
        tools = [
            {"type": "function", "function": {"name": "computer_probe"}},
            {"type": "function", "function": {"name": "computer_fast"}},
            {"type": "function", "function": {"name": "computer_click"}},
        ]
        monkeypatch.delenv("NEUROVA_CU_PROBE", raising=False)
        on = mode_exposure.applyComputerModeGate(tools, decision=decision)
        assert {t["function"]["name"] for t in on} == {
            "computer_probe", "computer_fast", "computer_click",
        }
        monkeypatch.setenv("NEUROVA_CU_PROBE", "off")
        off = mode_exposure.applyComputerModeGate(tools, decision=decision)
        assert {t["function"]["name"] for t in off} == {"computer_fast", "computer_click"}

    def test_descriptionEvalCaseRegistered(self):
        from neurova.benchmark.computer_use_cases import computerUseCases

        ids = {case.case_id for case in computerUseCases()}
        assert "computer-probe-readonly-v1" in ids

    def test_refusalVocabularyUnchanged(self):
        assert "unsupported_method" in REFUSAL_CODES
        assert len(REFUSAL_CODES) == 26
