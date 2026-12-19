# -*- coding: utf-8 -*-
"""A2 · 快慢双模工具面契约（单锚点批 + 单一声明源）。

覆盖：
- schema 形状从结构上禁止多锚点/steps/未知 action/未知键；
- `FAST_ACTIONS` 映射 12 类安全动作 → 既有工具名，参数经 normalize_computer_params；
- `fast_tool_manifest` 单源投影：schema/治理面/参数面/分派/前景/可重现/系统面逐名一致；
- `validateFastPlan` 形状校验：pointer/single/typing 尾链约束、上下文缩放上限、
  坐标锚点 fresh frame_id、超长文本、整批拒绝（错误带既有拒绝码）。
"""
from __future__ import annotations

import pytest

from neurova.computer_use import fast_batch as fb
from neurova.computer_use import fast_tool_manifest as manifest
from neurova.computer_use import mode_resolver as mr


class TestSchemaShape:
    def test_topLevelIsSingleAnchorPlusFollowupsOnly(self):
        schema = manifest.fastToolSchema()
        params = schema["parameters"]
        assert set(params["properties"]) == {"frame_id", "anchor", "followups"}
        assert params["required"] == ["anchor"]
        assert params.get("additionalProperties") is False
        # 多锚点/steps 形态在 schema 里不可表达
        for forbidden in ("steps", "anchors", "anchor2", "actions"):
            assert forbidden not in params["properties"]

    def test_anchorAndFollowupAreSingleActionObjects(self):
        schema = manifest.fastToolSchema()
        props = schema["parameters"]["properties"]
        anchor = props["anchor"]
        followup = props["followups"]["items"]
        for obj in (anchor, followup):
            assert obj["type"] == "object"
            assert obj["required"] == ["action"]
            assert obj.get("additionalProperties") is False
            assert set(obj["properties"]["action"]["enum"]) == set(fb.FAST_ACTIONS)
            for forbidden in ("steps", "anchors", "followups"):
                assert forbidden not in obj["properties"]
        assert props["followups"]["type"] == "array"

    def test_descriptionIsShortAndDeclaresAnchorAndFrame(self):
        desc = manifest.fastToolSchema()["description"]
        assert len(desc) <= 140, f"computer_fast 描述过长会击穿展示预算: {len(desc)}"
        for marker in ("anchor", "followups", "frame_id"):
            assert marker in desc, f"模型可见描述缺契约标记 {marker}"

    def test_runtimeAndDeclarationsPresent(self):
        schema = manifest.fastToolSchema()
        assert schema["capability"]["readOnly"] is False
        assert schema["capability"]["concurrentSafe"] is False
        assert schema["interactive_desktop"] is True
        runtime = schema["runtime"]
        assert runtime["default_timeout_ms"] == 60000
        assert runtime["idempotent"] is False


class TestManifestProjectionIsSingleSource:
    def test_allToolFacesContainFastTool(self):
        from neurova.builtin_tools import (
            _BUILTIN_SCHEMAS,
            _NON_REPRODUCIBLE_TOOLS,
            is_builtin_tool_reproducible,
        )
        from neurova.computer_use import FOREGROUND_DESKTOP_TOOLS
        from neurova.skills.permissions import tool_category
        from neurova.tool_executor import (
            _COMPUTER_TOOL_PARAM_KEYS,
            COMPUTER_USE_TOOLS,
            ToolExecutor,
            computerActionRefreshTools,
        )

        name = manifest.FAST_TOOL_SPEC["name"]
        assert name == "computer_fast"
        assert name in _BUILTIN_SCHEMAS
        assert _BUILTIN_SCHEMAS[name]["description"] == manifest.fastToolSchema()["description"]
        assert name in COMPUTER_USE_TOOLS
        assert set(_COMPUTER_TOOL_PARAM_KEYS[name]) == set(manifest.fastToolParamWhitelist())
        assert ToolExecutor._builtin_dispatch[name] == manifest.FAST_TOOL_SPEC["dispatch"]
        assert name in FOREGROUND_DESKTOP_TOOLS
        assert name in computerActionRefreshTools()
        assert name in _NON_REPRODUCIBLE_TOOLS
        assert is_builtin_tool_reproducible(name) is False
        assert tool_category(name) == "system"

    def test_projectionMatchesManifestForEveryContainer(self):
        from neurova.computer_use import FOREGROUND_DESKTOP_TOOLS
        from neurova.tool_executor import _COMPUTER_TOOL_PARAM_KEYS, ToolExecutor

        proj = manifest.manifestProjection()
        assert set(proj["foreground"]) <= set(FOREGROUND_DESKTOP_TOOLS)
        assert proj["dispatch"].items() <= ToolExecutor._builtin_dispatch.items()
        for name, params in proj["param_keys"].items():
            assert set(_COMPUTER_TOOL_PARAM_KEYS[name]) == set(params)


class TestFastActionsTable:
    def test_twelveActionsMapToExistingTools(self):
        from neurova.builtin_tools import _BUILTIN_SCHEMAS
        from neurova.tool_executor import _COMPUTER_TOOL_PARAM_KEYS, COMPUTER_USE_TOOLS

        assert set(fb.FAST_ACTIONS) == set(mr.FAST_ACTION_ORDER)
        assert len(fb.FAST_ACTIONS) == 12
        for action, spec in fb.FAST_ACTIONS.items():
            tool = spec["tool"]
            assert tool in COMPUTER_USE_TOOLS, f"{action} -> {tool} 不在桌面面"
            assert tool in _BUILTIN_SCHEMAS, f"{action} -> {tool} 无 schema"
            allowed = _COMPUTER_TOOL_PARAM_KEYS[tool]
            for param in spec["params"]:
                assert param in allowed, f"{action}.{param} 不在 {tool} 参数白名单"

    def test_paramsGoThroughNormalizeComputerParams(self):
        from neurova.tool_executor import normalize_computer_params

        for action, spec in fb.FAST_ACTIONS.items():
            tool = spec["tool"]
            sample = {}
            for param in spec["params"]:
                if param == "button":
                    sample[param] = "primary"
                elif param in ("x", "y", "start_x", "start_y", "end_x", "end_y", "duration", "interval"):
                    sample[param] = 1
                elif param in ("exact", "ignore_case"):
                    sample[param] = False
                elif param in ("args",):
                    sample[param] = ["--x"]
                elif param in ("region",):
                    sample[param] = {"x": 0, "y": 0, "width": 10, "height": 10}
                elif param in ("index", "repeat", "stable_ms", "timeout_ms", "poll_interval_ms", "generation", "match_index", "surface_hwnd", "scroll_x", "scroll_y"):
                    sample[param] = 0
                else:
                    sample[param] = "v"
            normalized = normalize_computer_params(tool, dict(sample))
            if "button" in normalized:
                assert normalized["button"] == "left", f"{action} button 归一失败"
            if "duration" in normalized:
                assert isinstance(normalized["duration"], float)

    def test_actionClassesCoverAllThreeKinds(self):
        classes = {spec["class"] for spec in fb.FAST_ACTIONS.values()}
        assert classes == {"pointer", "typing", "single"}


class TestValidateFastPlanShape:
    def test_validTypingChainProducesPlanAndDigest(self):
        plan = fb.validateFastPlan(
            {
                "anchor": {"action": "type", "text": "Hello"},
                "followups": [
                    {"action": "key", "key": "enter"},
                    {"action": "wait", "condition": "stable", "stable_ms": 200},
                ],
            },
            sessionKey="s1",
            maxFollowups=7,
        )
        assert plan.anchor.action == "type"
        assert plan.anchor.tool == "computer_type"
        assert [s.action for s in plan.followups] == ["key", "wait"]
        assert plan.digest and len(plan.digest) >= 16
        assert plan.total_steps() == 3
        # 同参数同 digest；改一字段 digest 变
        other = fb.validateFastPlan(
            {
                "anchor": {"action": "type", "text": "Hello"},
                "followups": [
                    {"action": "key", "key": "enter"},
                    {"action": "wait", "condition": "stable", "stable_ms": 200},
                ],
            },
            sessionKey="s1",
            maxFollowups=7,
        )
        assert other.digest == plan.digest
        changed = fb.validateFastPlan(
            {"anchor": {"action": "type", "text": "Hello!"}, "followups": []},
            sessionKey="s1", maxFollowups=7,
        )
        assert changed.digest != plan.digest

    @pytest.mark.parametrize(
        "payload",
        [
            {"anchor": [{"action": "type", "text": "a"}], "followups": []},
            {"anchor": {"action": "type", "text": "a"}, "followups": [], "steps": []},
            {"anchor": {"action": "explode"}, "followups": []},
            {"anchor": {"action": "type", "text": "a", "bogus": 1}, "followups": []},
            {"anchor": {"action": "click", "x": 1, "y": 2}, "followups": [{"action": "type", "text": "a"}]},
            {"anchor": {"action": "set_value", "value": "a", "index": 1}, "followups": [{"action": "key", "key": "enter"}]},
            {"anchor": {"action": "type"}, "followups": []},
            {"anchor": {"action": "key", "key": ""}, "followups": []},
            {"anchor": {"action": "wait", "condition": "bogus"}, "followups": []},
            {"anchor": {"action": "open"}, "followups": []},
            {"anchor": {"action": "open", "name": "Notepad", "executable": "C:/np.exe"}, "followups": []},
            {"anchor": {"action": "type", "text": "a"}, "followups": [{"action": "click", "x": 1, "y": 2}]},
            {"anchor": {"action": "scroll"}, "followups": []},
        ],
    )
    def test_malformedShapeRejectedAtomically(self, payload):
        with pytest.raises(fb.FastPlanError) as exc:
            fb.validateFastPlan(payload, sessionKey="s1", maxFollowups=7)
        assert exc.value.refusal_code in ("missing_params", "unsupported_method", "stale_frame")

    def test_pointerAnchorOnlyAllowsEmptyOrSingleWait(self):
        ok = fb.validateFastPlan(
            {"anchor": {"action": "click", "x": 1, "y": 2}, "frame_id": "f-1",
             "followups": [{"action": "wait", "condition": "changed"}]},
            frame_id_checker=lambda sessionKey, frameId: (True, ""),
            sessionKey="s1", maxFollowups=7,
        )
        assert ok.anchor.requires_frame is True
        with pytest.raises(fb.FastPlanError) as exc:
            fb.validateFastPlan(
                {"anchor": {"action": "click", "x": 1, "y": 2}, "frame_id": "f-1",
                 "followups": [{"action": "wait", "condition": "changed"}, {"action": "wait", "condition": "stable"}]},
                frame_id_checker=lambda s, f: (True, ""), sessionKey="s1", maxFollowups=7,
            )
        assert exc.value.refusal_code == "unsupported_method"

    def test_typingTailLimitedByContextMaxFollowups(self):
        followups = [{"action": "key", "key": "a"} for _ in range(4)]
        with pytest.raises(fb.FastPlanError) as exc:
            fb.validateFastPlan(
                {"anchor": {"action": "type", "text": "x"}, "followups": followups},
                sessionKey="s1", maxFollowups=2,
            )
        assert exc.value.refusal_code == "missing_params"
        with pytest.raises(fb.FastPlanError):
            fb.validateFastPlan(
                {"anchor": {"action": "type", "text": "x"},
                 "followups": [{"action": "key", "key": "a"} for _ in range(8)]},
                sessionKey="s1", maxFollowups=7,
            )

    def test_coordinateAnchorRequiresFreshFrame(self):
        payload = {"anchor": {"action": "click", "x": 1, "y": 2}, "followups": []}
        with pytest.raises(fb.FastPlanError) as exc:
            fb.validateFastPlan(payload, frame_id_checker=lambda s, f: (True, ""),
                                 sessionKey="s1", maxFollowups=7)
        assert exc.value.refusal_code == "stale_frame"
        with pytest.raises(fb.FastPlanError) as exc:
            fb.validateFastPlan(
                {**payload, "frame_id": "f-old"},
                frame_id_checker=lambda s, f: (False, "stale_frame"),
                sessionKey="s1", maxFollowups=7,
            )
        assert exc.value.refusal_code == "stale_frame"

    def test_textBudgetRejected(self):
        with pytest.raises(fb.FastPlanError) as exc:
            fb.validateFastPlan(
                {"anchor": {"action": "type", "text": "x" * (mr.MAX_BATCH_TEXT_CHARS + 1)},
                 "followups": []},
                sessionKey="s1", maxFollowups=7,
            )
        assert exc.value.refusal_code == "missing_params"

    def test_stepIndexIdentifiesOffender(self):
        with pytest.raises(fb.FastPlanError) as exc:
            fb.validateFastPlan(
                {"anchor": {"action": "type", "text": "ok"},
                 "followups": [{"action": "key", "key": "enter"}, {"action": "bogus"}]},
                sessionKey="s1", maxFollowups=7,
            )
        assert exc.value.step_index == 2
        assert exc.value.followup_index == 1
