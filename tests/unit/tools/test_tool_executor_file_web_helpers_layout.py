# -*- coding: utf-8 -*-
"""ToolExecutor 文件/Web 辅助方法布局契约。"""
import ast
from pathlib import Path

from neurova.tool_executor import ToolExecutor
from neurova.tool_layers import file_data_tools, web_research_tools


PROJECT_ROOT = Path(__file__).resolve().parents[3]
FILE_METHODS = {
    "_is_git_rce_config_key",
    "_workspace_base",
    "_resolve_agent_path",
    "_safe_search_base",
    "_path_within",
    "_list_files_sync",
    "_search_files_sync",
    "_resolve_pdf_images",
    "_artifactOwnerUserId",
    "_resolve_pdf_target_path",
}
WEB_METHODS = {
    "_blocking_fetch",
    "_searxng_search",
    "_html_to_text",
    "_search_structured",
    "_web_reach_call",
}
FILE_CONSTANTS = {
    "_SEARCH_SKIP_DIRS",
    "_PARSE_TEXT_EXTS",
    "_PARSE_MAX_BYTES",
    "_GIT_ALLOWED_SUBCOMMANDS",
    "_GIT_REPO_ANCHOR_OPTIONS",
    "_PDF_MAX_IMAGES",
    "_PDF_MAX_IMAGE_BYTES",
}


def testFileHelpersAreOwnedByFileDataMixin():
    for methodName in FILE_METHODS:
        method = getattr(ToolExecutor, methodName)
        assert method.__module__ == file_data_tools.__name__, (
            f"{methodName} 仍由 {method.__module__} 提供，应迁入文件工具族"
        )
    for constantName in FILE_CONSTANTS:
        assert getattr(ToolExecutor, constantName) is getattr(file_data_tools.FileDataToolsMixin, constantName)


def testWebHelpersAreOwnedByWebResearchMixin():
    for methodName in WEB_METHODS:
        method = getattr(ToolExecutor, methodName)
        assert method.__module__ == web_research_tools.__name__, (
            f"{methodName} 仍由 {method.__module__} 提供，应迁入 Web 工具族"
        )


def testHelpersAreNotDuplicatedInImplementation():
    source = (PROJECT_ROOT / "neurova/tool_layers/tool_executor_impl.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    executor = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "ToolExecutor"
    )
    defined = {
        node.name for node in executor.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert not (defined & (FILE_METHODS | WEB_METHODS)), (
        f"主实现仍重复定义文件/Web 辅助方法: {sorted(defined & (FILE_METHODS | WEB_METHODS))}"
    )


def testWebReachKeepsExecutorLogChannel():
    assert web_research_tools._executorLogger.name == "neurova.tool_executor"
