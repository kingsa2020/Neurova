"""OPT-07：通用局部名按领域消歧，公开关键字契约保持不变。"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

from neurova.core.ast_scan import parseSource, sourceCode
from neurova.llm.provider_manager import ProviderConfig
from neurova.api.endpoints import channel_config
from neurova.channels.runner_bridge import ChannelProcessSupervisor

REPO_ROOT = Path(__file__).resolve().parents[3]

PROVIDER_SCOPES = {
    "builtinProviderDefs": {"data"},
    "to_dict": {"data"},
    "from_dict": {"data"},
    "_load_config": {"data"},
    "_save_config": {"data"},
    "export_config": {"data"},
    "import_config": {"data"},
}
CHANNEL_SCOPES = {
    "get_channel_qrcode": {"handler"},
    "get_channel_qrcode_status": {"handler"},
    "bootstrap_channel_adapters": {"manager"},
    "ingress_stats": {"manager"},
    "list_configs": {"manager"},
    "get_config": {"manager"},
    "create_or_update_config": {"manager"},
    "migrate_agent_configs": {"manager"},
    "delete_config": {"manager"},
    "_create_adapter_for_agent": {"manager"},
    "_create_adapter": {"manager"},
}


class _LocalBindingScan(ast.NodeVisitor):
    """收集当前函数局部绑定，排除嵌套作用域。"""

    def __init__(self, forbidden: set[str]):
        self.forbidden = forbidden
        self.offenders: list[tuple[str, int]] = []

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Store) and node.id in self.forbidden:
            self.offenders.append((node.id, node.lineno))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        return

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name in self.forbidden:
            self.offenders.append((node.name, node.lineno))
        self.generic_visit(node)


def _scanFunction(function: ast.FunctionDef | ast.AsyncFunctionDef, forbidden: set[str]):
    scanner = _LocalBindingScan(forbidden)
    for statement in function.body:
        scanner.visit(statement)
    return sorted(scanner.offenders, key=lambda item: (item[1], item[0]))


def _functionScopes(relativePath: str) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    path = REPO_ROOT / relativePath
    tree = parseSource(sourceCode(path), filename=str(path))
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def test_binding_scan_distinguishes_locals_arguments_and_nested_scopes():
    tree = parseSource(
        "def probe(data, *, manager=None):\n"
        "    data = data.copy()\n"
        "    handler = object()\n"
        "    def nested():\n"
        "        manager = object()\n",
        filename="<binding-scan-self-check>",
    )
    assert _scanFunction(tree.body[0], {"data", "handler", "manager"}) == [
        ("data", 2),
        ("handler", 3),
    ]


def test_provider_generic_locals_are_domain_named():
    scopes = _functionScopes("neurova/llm/provider_manager.py")
    offenders = {
        name: _scanFunction(scopes[name], forbidden)
        for name, forbidden in PROVIDER_SCOPES.items()
    }
    assert {name: hits for name, hits in offenders.items() if hits} == {}


def test_channel_generic_locals_are_domain_named():
    scopes = _functionScopes("neurova/api/endpoints/channel_config.py")
    offenders = {
        name: _scanFunction(scopes[name], forbidden)
        for name, forbidden in CHANNEL_SCOPES.items()
    }
    assert {name: hits for name, hits in offenders.items() if hits} == {}


def test_provider_public_data_keyword_remains_supported():
    parameters = inspect.signature(ProviderConfig.from_dict).parameters
    assert "data" in parameters
    payload = {
        "id": "keyword-provider",
        "name": "Keyword Provider",
        "provider": "openai",
        "base_url": "https://example.invalid/v1",
        "models": ["model-a"],
    }
    restored = ProviderConfig.from_dict(data=payload)
    assert restored.id == "keyword-provider"
    assert restored.models == ["model-a"]
    assert payload["models"] == ["model-a"], "公开入参不得被内部清洗原地改写"


def test_channel_public_manager_keywords_remain_supported():
    for endpoint in (
        channel_config.bootstrap_channel_adapters,
        channel_config._create_adapter_for_agent,
        channel_config._create_adapter,
    ):
        parameter = inspect.signature(endpoint).parameters["manager"]
        assert parameter.kind in (
            inspect.Parameter.KEYWORD_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    assert "manager" in inspect.signature(ChannelProcessSupervisor).parameters
