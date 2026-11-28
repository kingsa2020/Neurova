# -*- coding: utf-8 -*-
"""ToolExecutor 工具族布局契约。

执行咽喉留在主实现，工具族执行体必须由同名 `*_tools.py` mixin 提供；
park 与项目治理独立成模块后，旧导入路径仍保持同一对象。
"""
from importlib import import_module
import importlib.util
import ast
from pathlib import Path

from neurova.tool_executor import ToolExecutor
from neurova.tool_layers import tool_executor_impl


FAMILIES = {
    "memory_tools": (
        "MemoryToolsMixin",
        {
            "_execute_recall_context_span", "_execute_context_compress",
            "_execute_context_status", "_execute_pool_search",
            "_execute_recall_history", "_execute_recall_query",
            "_execute_memory_search", "_execute_graph_search",
        },
    ),
    "web_research_tools": (
        "WebResearchToolsMixin",
        {
            "_execute_web_search", "_execute_weather",
            "_execute_web_fetch", "_execute_deep_research",
        },
    ),
    "file_data_tools": (
        "FileDataToolsMixin",
        {
            "_execute_file_read", "_execute_enterprise_data_query",
            "_execute_query_database", "_execute_file_parse",
            "_execute_file_write", "_execute_file_create",
            "_execute_file_delete", "_execute_file_edit", "_execute_git",
            "_execute_file_list", "_execute_file_search", "_execute_write_pdf",
        },
    ),
    "computer_tools": (
        "ComputerToolsMixin",
        {
            "_execute_computer_screenshot", "_execute_computer_click",
            "_execute_computer_type", "_execute_computer_scroll",
            "_execute_computer_key", "_execute_computer_paste",
            "_execute_computer_drag", "_execute_computer_shell",
            "_execute_exec_command", "_execute_write_stdin",
            "_execute_update_plan", "_execute_computer_point_at",
            "_execute_computer_doc_edit", "_execute_computer_ssh_exec",
            "_execute_computer_dom_snapshot", "_execute_computer_list_windows",
            "_execute_computer_click_element", "_execute_computer_set_value",
            "_execute_computer_som_snapshot", "_execute_computer_click_mark",
        },
    ),
    "browser_tools": (
        "BrowserToolsMixin",
        {
            "_execute_browser_navigate", "_execute_browser_click",
            "_execute_browser_type", "_execute_browser_screenshot",
            "_execute_browser_extract_text", "_execute_browser_dom_snapshot",
            "_execute_browser_dom_read", "_execute_browser_click_role",
            "_execute_browser_fill_role", "_execute_browser_click_ref",
            "_execute_browser_fill_ref", "_execute_browser_tab_open",
            "_execute_browser_tab_list", "_execute_browser_tab_switch",
            "_execute_browser_tab_close", "_execute_browser_eval",
            "_execute_browser_back", "_execute_browser_forward",
            "_execute_browser_reload", "_execute_browser_wait",
            "_execute_browser_scroll", "_execute_browser_press",
            "_execute_browser_hover", "_execute_browser_select",
            "_execute_browser_check", "_execute_browser_cookies",
            "_execute_browser_storage", "_execute_browser_console",
            "_execute_browser_download", "_execute_browser_pdf",
            "_execute_browser_drag", "_execute_browser_upload",
            "_execute_browser_install", "_execute_youtube_transcript",
            "_execute_browser_read", "_execute_bilibili_search",
            "_execute_rss_read", "_execute_v2ex_hot",
            "_execute_social_search", "_execute_agent_reach",
        },
    ),
    "delegation_tools": (
        "DelegationToolsMixin",
        {
            "_execute_escalate", "_execute_submit_result",
            "_execute_request_approval", "_execute_decide_approval",
            "_execute_spawn_subagent", "_execute_subagent_status",
            "_execute_list_teams", "_execute_dispatch_team",
            "_execute_propose_team", "_execute_project_create",
            "_execute_project_list", "_execute_project_detail",
            "_execute_room_post", "_execute_continue_subagent",
            "_execute_cancel_subagent", "_execute_rollback_subagent",
            "_execute_list_agents", "_execute_ask_user",
        },
    ),
    "workflow_tools": (
        "WorkflowToolsMixin",
        {
            "_execute_workflow_agent_tool", "_execute_scripted_workflow",
            "_execute_custom_node_create", "_execute_custom_node_update",
            "_execute_custom_node_activate", "_execute_custom_node_delete",
            "_execute_workflow_definition_get", "_execute_workflow_definition_update",
            "_execute_workflow_definition_duplicate", "_execute_workflow_rollback",
            "_execute_workflow_publish", "_execute_workflow_execute",
            "_execute_node_env_preflight", "_execute_workflow_repair",
            "_execute_build_batch_compensate", "_execute_sync_nodes",
            "_execute_schedule_task", "_execute_orchestrate_tools",
        },
    ),
    "skill_tools": (
        "SkillToolsMixin",
        {"_execute_create_skill", "_execute_discover_skills"},
    ),
    "code_execution_tools": (
        "CodeExecutionToolsMixin",
        {"_execute_run_code"},
    ),
    "text_call_tools": (
        "TextCallToolsMixin",
        {
            "_ensure_messages_list", "_protected_ranges", "_in_protected",
            "_parse_call_json", "_balanced_json_start",
            "_extract_repaired_tool_calls", "_execute_from_text",
            "execute_text_tool_calls",
        },
    ),
}

CORE_METHODS = {
    "_execute_single_tool", "_execute_single_tool_inner",
    "_execute_tool_core", "_execute_builtin_tool",
}

NINE_GROUP_FAMILIES = {
    "code_execution_tools": (
        "CodeExecutionToolsMixin",
        {"_runCodeStrongIsolation", "_execCommandStrongIsolation"},
    ),
    "skill_tools": ("SkillToolsMixin", {"execute_skill_tool"}),
    "tool_park": ("ToolParkMixin", {"_parkedToolExecution", "_parkWatcher"}),
    "tool_feedback_tools": ("ToolFeedbackMixin", {"on_tool_executed"}),
    "cli_tools": ("CliToolsMixin", {"execute_cli_tool"}),
    "tool_runtime": (
        "ToolRuntimeMixin", {"_recordToolSpanEvent", "_resolveToolTimeoutSeconds"},
    ),
    "tool_contract_tools": (
        "ToolContractMixin",
        {"_parse_params", "_get_builtin_tool_params", "get_tool_messages", "clear_tool_messages"},
    ),
}

NINE_GROUP_HELPERS = {
    "tool_session_security": {
        "TOOL_UNTRUSTED_SESSION_CODE", "_CREDENTIAL_GATED_TOOLS",
        "toolUntrustedSessionResult", "untrustedSessionContext",
    },
    "tool_result_projection": {
        "TOOL_RESULT_PROJECTION_CHARS", "_TOOL_PROJECTION_EDGE_SHARE",
        "TOOL_SPAN_ERROR_CHARS", "toolResultLooksFailed", "projectToolResult",
    },
}


def _loadModule(moduleName: str):
    assert importlib.util.find_spec(moduleName) is not None, f"缺少工具族模块 {moduleName}"
    return import_module(moduleName)


def testPublicFacadeKeepsExecutorIdentity():
    assert ToolExecutor is tool_executor_impl.ToolExecutor


def testToolFamiliesAreOwnedByDeclaredMixins():
    for moduleName, (className, methods) in FAMILIES.items():
        module = _loadModule(f"neurova.tool_layers.{moduleName}")
        mixin = getattr(module, className)
        assert mixin in ToolExecutor.__mro__, f"ToolExecutor 未继承 {className}"
        for methodName in methods:
            method = getattr(ToolExecutor, methodName)
            assert method.__module__ == module.__name__, (
                f"{methodName} 仍由 {method.__module__} 提供，应迁入 {module.__name__}"
            )


def testExecutionThroatStaysInImplementation():
    for methodName in CORE_METHODS:
        assert getattr(ToolExecutor, methodName).__module__ == tool_executor_impl.__name__


def testParkAndProjectGovernanceModulesPreserveLegacyImports():
    park = _loadModule("neurova.tool_layers.tool_park")
    for symbol in ("toolParkEnabled", "recordParkResult", "parkResultSnapshot"):
        assert getattr(tool_executor_impl, symbol) is getattr(park, symbol)

    governance = _loadModule("neurova.tool_layers.project_governance")
    for symbol in (
        "_registerPendingProjectGovernance", "applyProjectGovernanceDecision",
        "_auditProjectAction", "_ledgerProjectEvent",
    ):
        assert getattr(tool_executor_impl, symbol) is getattr(governance, symbol)


TEXT_CALL_CONSTANTS = {
    "_REPAIR_MAX_PAYLOAD_BYTES", "_XMLISH_RE", "_HARMONY_RE",
    "_TRAILER_MARKER_RE", "_CODE_FENCE_RE", "_TOOLCALL_XML_RE",
    "_TOOLCALL_PARAM_RE",
}


def testTextCallConstantsMoveWithTheirMixin():
    textCalls = _loadModule("neurova.tool_layers.text_call_tools")
    for constantName in TEXT_CALL_CONSTANTS:
        assert constantName in textCalls.TextCallToolsMixin.__dict__
        assert constantName not in ToolExecutor.__dict__
        assert getattr(ToolExecutor, constantName) is getattr(textCalls.TextCallToolsMixin, constantName)


def testTextCallHelpersAreNotDuplicatedInImplementation():
    source = (Path(__file__).resolve().parents[3] / "neurova/tool_layers/tool_executor_impl.py").read_text(
        encoding="utf-8"
    )
    executor = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.ClassDef) and node.name == "ToolExecutor"
    )
    definedMethods = {
        node.name for node in executor.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assignedNames = {
        target.id for node in executor.body if isinstance(node, ast.Assign)
        for target in node.targets if isinstance(target, ast.Name)
    }
    textMethods = set(FAMILIES["text_call_tools"][1])
    assert not (definedMethods & textMethods)
    assert not (assignedNames & TEXT_CALL_CONSTANTS)


def testNineGroupMethodsAreOwnedByDeclaredMixins():
    for moduleName, (className, methods) in NINE_GROUP_FAMILIES.items():
        module = _loadModule(f"neurova.tool_layers.{moduleName}")
        mixin = getattr(module, className)
        assert mixin in ToolExecutor.__mro__, f"ToolExecutor 未继承 {className}"
        for methodName in methods:
            method = getattr(ToolExecutor, methodName)
            assert method.__module__ == module.__name__, (
                f"{methodName} 仍由 {method.__module__} 提供，应迁入 {module.__name__}"
            )


def testNineGroupMethodsAreNotDuplicatedInImplementation():
    source = (Path(__file__).resolve().parents[3] / "neurova/tool_layers/tool_executor_impl.py").read_text(
        encoding="utf-8"
    )
    executor = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.ClassDef) and node.name == "ToolExecutor"
    )
    definedMethods = {
        node.name for node in executor.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    movedMethods = {
        methodName
        for _className, methods in NINE_GROUP_FAMILIES.values()
        for methodName in methods
    }
    assert not (definedMethods & movedMethods)


def _methodProviders(methodName: str):
    return [owner for owner in ToolExecutor.__mro__ if methodName in owner.__dict__]


def testNineGroupMethodsHaveExactlyOneMixinOwner():
    for moduleName, (_className, methods) in NINE_GROUP_FAMILIES.items():
        for methodName in methods:
            providers = _methodProviders(methodName)
            assert len(providers) == 1, f"{methodName} 存在重复实现: {providers}"
            assert providers[0].__module__ == f"neurova.tool_layers.{moduleName}"


def testDuplicateMixinMethodWouldBeDetected():
    class FirstMixin:
        def duplicated(self):
            return None

    class SecondMixin:
        def duplicated(self):
            return None

    class Combined(FirstMixin, SecondMixin):
        pass

    providers = [owner for owner in Combined.__mro__ if "duplicated" in owner.__dict__]
    assert len(providers) == 2


def testNineGroupHelperSymbolsHaveSingleOwners():
    import neurova.tool_executor as publicFacade
    from neurova.tool_layers import tool_executor_impl

    for moduleName, symbols in NINE_GROUP_HELPERS.items():
        module = _loadModule(f"neurova.tool_layers.{moduleName}")
        for symbol in symbols:
            owned = getattr(module, symbol)
            assert getattr(tool_executor_impl, symbol) is owned
            assert getattr(publicFacade, symbol) is owned


def testNineGroupHelperSymbolsAreNotRedefinedInImplementation():
    source = (Path(__file__).resolve().parents[3] / "neurova/tool_layers/tool_executor_impl.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    definedFunctions = {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assignedNames = {
        target.id
        for node in tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    helperSymbols = set().union(*NINE_GROUP_HELPERS.values())
    assert not (definedFunctions & helperSymbols)
    assert not (assignedNames & helperSymbols)
