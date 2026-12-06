# -*- coding: utf-8 -*-
"""零引用死符号退役守卫（审计 2026-12-03 §5.2 三项 + T2 死路径）。

- `create_agent_tools_mcp_server`：工厂无人调用（生产走 build_asgi）；
- `callLegacyStream` / `raiseForLlmErrorDict`：语义已由
  `legacy_stream_turn.consumeLegacyStream` + `BaseAgentLoop._raise_for_error_dict`
  单源承接，本模块内仅自引用；
- `get_admin_service`：app_state 直接以 AdminService(storage_dir) 构造单源，
  单例 getter 与 _singleton 零消费。
"""

import ast
import importlib
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _module_has_symbol(rel: str, symbol: str) -> bool:
    path = PROJECT_ROOT / rel
    if not path.exists():
        return False
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    return any(
        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == symbol
        for n in ast.walk(tree)
    )


def testCreateAgentToolsMcpServerFactoryRetired():
    assert not _module_has_symbol(
        "neurova/mcp_agent_tools_server.py", "create_agent_tools_mcp_server"
    )


def testCallLegacyStreamRetired():
    assert not _module_has_symbol("neurova/agent/legacy_call.py", "callLegacyStream")
    assert not _module_has_symbol("neurova/agent/legacy_call.py", "raiseForLlmErrorDict")


def testGetAdminServiceGetterRetired():
    assert not _module_has_symbol("neurova/admin/admin_service.py", "get_admin_service")
    with pytest.raises(AttributeError):
        importlib.import_module("neurova.admin.admin_service").get_admin_service  # noqa: B018
