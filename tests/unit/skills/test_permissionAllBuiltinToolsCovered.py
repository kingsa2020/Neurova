# -*- coding: utf-8 -*-
"""C2 权限默认拒绝 + 全量内置工具分类覆盖。

根因（审计 F-01 / NEW-AGENT-4）：
- `SkillPermissions.allows_tool()` 在 `tool_categories()` 为空时直接放行，
  175 个内置工具里有 108 个未分类（含 `git` / `computer_drag` /
  `device_open_url` / `workflow_execute` / `write_stdin` 等写副作用工具）；
- `_declaredIsolationTools()` 在 import 期一次性并入并在异常时静默退化为
  空集，声明了 `sandbox_required` 的工具异常后永久掉出系统面。

判据：
1. 全部内置工具（BUILTIN_SCHEMAS）必须逐名落入六类分类表之一，或显式列入
   平台只读安全工具白名单——缺一即红；
2. 未分类且不在平台白名单的工具，对声明了权限的技能必须 fail-closed；
3. `sandbox_required` 投影在调用期解析，失败不缓存、不静默，且偏 fail-closed。
"""

from __future__ import annotations

import pytest

import neurova.skills.permissions as permissions
from neurova.builtin_tool_schema_catalog import BUILTIN_SCHEMAS
from neurova.skills.permissions import (
    SkillPermissions,
    _CATEGORY_TOOLS,
    tool_categories,
    tool_category,
)


def _platformWhitelist() -> set:
    return set(getattr(permissions, "_PLATFORM_READ_ONLY_TOOLS", ()))


# ═══════════════════════════════════════════════════════════════
# 一、全量内置工具覆盖：分类或平台白名单，缺一即红
# ═══════════════════════════════════════════════════════════════


class TestAllBuiltinToolsCovered:
    def test_builtinSchemaCountIsPinned(self):
        """实测基线 178（A2 computer_fast + B3 computer_probe + HS-14 memory_reflect）；工具面变更后需同步复核分类表。"""
        assert len(BUILTIN_SCHEMAS) == 181, (
            f"内置工具面已变为 {len(BUILTIN_SCHEMAS)} 个，分类覆盖测试需同步复核"
        )

    def test_everyBuiltinToolIsCategorizedOrPlatformWhitelisted(self):
        whitelist = _platformWhitelist()
        missing = sorted(
            name
            for name in BUILTIN_SCHEMAS
            if not tool_categories(name) and name not in whitelist
        )
        assert missing == [], (
            f"这些内置工具既不在六类分类表、也不在平台只读白名单：{missing}"
        )

    def test_platformWhitelistIsExplicitAndOnlyReadonlySafe(self):
        assert hasattr(permissions, "_PLATFORM_READ_ONLY_TOOLS"), (
            "平台只读安全工具必须收口为显式白名单集合"
        )
        whitelist = _platformWhitelist()
        assert {"memory_search", "planning", "update_plan"} <= whitelist
        assert whitelist <= set(BUILTIN_SCHEMAS), sorted(whitelist - set(BUILTIN_SCHEMAS))
        # 平台白名单只收"纯平台只读安全"工具；planning 是既有契约点名的纯平台能力
        # （无六类能力面访问，存量声明测试要求其不受能力面约束），显式列出例外。
        nonReadonly = sorted(
            name
            for name in whitelist
            if name != "planning"
            and not (
                isinstance(BUILTIN_SCHEMAS[name].get("capability"), dict)
                and BUILTIN_SCHEMAS[name]["capability"].get("readOnly") is True
            )
        )
        assert nonReadonly == [], (
            f"平台只读白名单混入了非只读工具：{nonReadonly}"
        )

    def test_categorizedToolsDoNotOverlapPlatformWhitelist(self):
        whitelist = _platformWhitelist()
        overlap = sorted(
            name for name in whitelist if tool_categories(name)
        )
        assert overlap == [], f"平台白名单不应再进分类表（否则会受能力面约束）：{overlap}"


# ═══════════════════════════════════════════════════════════════
# 二、未分类/未知工具 fail-closed（不再默认放行）
# ═══════════════════════════════════════════════════════════════


class TestDeclaredSkillFailsClosedForUnknownTools:
    def test_unknownToolIsDenied(self):
        """未在分类表、未在平台白名单、未在显式 tools 白名单 → 拒绝。"""
        p = SkillPermissions()
        assert p.allows_tool("totally_unknown_tool") is False
        assert tool_category("totally_unknown_tool") is None

    @pytest.mark.parametrize(
        "name",
        [
            # 审计 F-01 点名的未分类写/副作用工具（逐名覆盖）
            "git",
            "write_stdin",
            "computer_click_text",
            "computer_clipboard_set",
            "computer_doc_edit",
            "computer_drag",
            "computer_key",
            "computer_paste",
            "computer_retry_alternative",
            "computer_window_control",
            "device_clipboard_write",
            "device_open_app",
            "device_open_url",
            "canvas_add_node",
            "canvas_apply_batch",
            "canvas_create",
            "canvas_run",
            "custom_node_create",
            "build_batch_compensate",
            "workflow_definition_duplicate",
            "workflow_definition_update",
            "workflow_execute",
            "workflow_publish",
            "workflow_repair",
            "workflow_rollback",
            "run_scripted_workflow",
            "schedule_task",
            "sync_nodes",
            "create_skill",
            "ask_user",
            "context_compress",
            "orchestrate_tools",
            "dispatch_team",
            "propose_team",
            "project_create",
            "room_post",
            "cancel_subagent",
            "rollback_subagent",
            "decide_subagent_approval",
            "request_approval",
            "agent_reach",
            "deep_research",
            "enterprise_data_query",
            "v2ex_hot",
            "file_parse",
            "query_database",
        ],
    )
    def test_riskyToolDeniedByEmptyDeclaration(self, name):
        assert SkillPermissions().allows_tool(name) is False, (
            f"{name} 在空权限声明 {{}} 下仍被放行——默认拒绝契约失效"
        )

    def test_otherCategoryGrantDoesNotLeakUncategorizedTools(self):
        p = SkillPermissions(network=True)
        for name in ("git", "computer_drag", "device_open_url", "write_stdin",
                     "workflow_execute", "schedule_task"):
            assert p.allows_tool(name) is False, f"仅声明 network 却放行了 {name}"

    def test_platformSafeToolsRemainAvailable(self):
        p = SkillPermissions()
        for name in (
            "memory_search", "memory_probe", "voice_memory_search",
            "graph_search", "pool_search", "recall_history",
            "recall_context_span", "recall_query", "context_status",
            "planning", "update_plan", "calculator", "get_datetime",
            "emotion_analyze", "discover_skills", "tool_catalog_search",
            "tool_doc", "list_agents", "list_teams", "project_list",
            "project_detail", "subagent_status", "escalate", "submit_result",
        ):
            assert p.allows_tool(name) is True, f"{name} 是平台只读安全工具，不应被收紧"

    def test_explicitWhitelistStillOverridesCategory(self):
        p = SkillPermissions(network=True, tools=["file_parse"])
        assert p.allows_tool("file_parse") is True


# ═══════════════════════════════════════════════════════════════
# 三、sandbox_required 投影：调用期解析、可重试、失败 fail-closed
# ═══════════════════════════════════════════════════════════════


class TestDeclaredIsolationProjectionIsDynamicAndFailClosed:
    def test_projectionFailureDeniesDeclaredTool(self, monkeypatch):
        """声明面解析异常时，声明隔离工具不得因异常被放行（含 system=true）。"""
        import neurova.builtin_tools as builtin_tools

        def boom():
            raise RuntimeError("registry unavailable")

        monkeypatch.setattr(builtin_tools, "list_sandbox_required_tools", boom)
        assert "system" not in tool_categories("computer_ssh_exec")
        assert skill_denies("computer_ssh_exec") is True, (
            "注册表异常时 computer_ssh_exec 仍被 system=true 放行——fail-open"
        )
        assert SkillPermissions(system=True).allows_tool("exec_command") is False

    def test_projectionIsRetriedOnLaterCall(self, monkeypatch):
        """首调失败不被缓存为空集；后续调用重试并拿到声明面。"""
        import neurova.builtin_tools as builtin_tools

        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("transient registry failure")
            return ["computer_ssh_exec"]

        monkeypatch.setattr(builtin_tools, "list_sandbox_required_tools", flaky)
        assert "system" not in tool_categories("computer_ssh_exec")
        assert "system" in tool_categories("computer_ssh_exec")
        assert len(calls) >= 2, "声明面未在调用期重试解析"
        assert SkillPermissions(system=True).allows_tool("computer_ssh_exec") is True

    def test_handwrittenSystemAndDeclarationProjectionMerge(self):
        """两条来源合流：手写登记与 sandbox_required 投影都在系统面内。"""
        assert "system" in tool_categories("spawn_subagent")  # 手写登记
        assert "system" in tool_categories("computer_ssh_exec")  # 声明投影
        assert "system" in _CATEGORY_TOOLS


def skill_denies(name: str) -> bool:
    """辅助：system=true 声明下是否仍拒绝（True=拒绝）。"""
    return SkillPermissions(system=True).allows_tool(name) is False


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
