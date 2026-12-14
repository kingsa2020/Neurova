# -*- coding: utf-8 -*-
"""浏览器门面拆分结构契约：尺寸、模块边界、方法单源与抽象实现闭环。"""

from __future__ import annotations

import ast
import importlib
import json
from collections import Counter
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE_DIR = REPO_ROOT / "neurova" / "computer_use"
FACADE = MODULE_DIR / "browser_manager.py"
BASELINE = REPO_ROOT / "scripts" / "ci" / "architecture_baseline.json"
SPLIT_MODULES = (
    "browser_contract",
    "browser_snapshot",
    "playwright_session",
    "playwright_observation",
    "playwright_actions",
)
MIXIN_NAMES = (
    "PlaywrightSessionMixin",
    "PlaywrightObservationMixin",
    "PlaywrightActionsMixin",
)


def _sourceLines(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def _classNodes(module: ast.Module) -> dict[str, ast.ClassDef]:
    return {
        node.name: node
        for node in module.body
        if isinstance(node, ast.ClassDef)
    }


def _definedMethods(cls: ast.ClassDef) -> Counter:
    """property getter/setter 是同一名字的两个定义，按原语义分别计数。"""
    return Counter(
        node.name
        for node in cls.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


def testFacadeStaysUnderHardCapAndBaselineMatchesActualLines() -> None:
    actual = _sourceLines(FACADE)
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    recorded = baseline["sizeBaselines"]["neurova/computer_use/browser_manager.py"]
    assert actual <= 3000, f"浏览器门面仍超过硬上限：{actual} 行"
    assert recorded == actual, f"尺寸基线未跟随实际行数：{recorded} != {actual}"


@pytest.mark.parametrize("moduleName", SPLIT_MODULES)
def testSplitModuleExists(moduleName: str) -> None:
    assert (MODULE_DIR / f"{moduleName}.py").is_file(), f"缺少拆分模块：{moduleName}"


def testPlaywrightMethodsHaveExactlyOneDefinitionAcrossMixinsAndShell() -> None:
    facadeTree = ast.parse(FACADE.read_text(encoding="utf-8"))
    shell = _classNodes(facadeTree)["PlaywrightBackend"]
    owners: dict[str, list[str]] = {}
    for moduleName, className in zip(SPLIT_MODULES[2:], MIXIN_NAMES):
        path = MODULE_DIR / f"{moduleName}.py"
        assert path.is_file(), f"缺少 mixin 模块：{moduleName}"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        mixin = _classNodes(tree)[className]
        for methodName, count in _definedMethods(mixin).items():
            owners.setdefault(methodName, []).extend([className] * count)
    for methodName, count in _definedMethods(shell).items():
        owners.setdefault(methodName, []).extend(["PlaywrightBackend"] * count)

    assert [name for name in owners if name == "initialize"] == ["initialize"]
    assert owners["initialize"] == ["PlaywrightBackend"], "initialize 必须留在原类壳"
    propertyNames = {"_context", "_tabs", "_active_target_id", "_consoleLog"}
    duplicates = {
        name: places
        for name, places in owners.items()
        if len(places) != 1
        and not (
            name in propertyNames
            and len(places) == 2
            and places[0] == places[1] == "PlaywrightSessionMixin"
        )
    }
    assert not duplicates, f"Playwright 方法/属性出现重复或缺失：{duplicates}"
    for name in propertyNames:
        assert owners[name] == ["PlaywrightSessionMixin", "PlaywrightSessionMixin"], (
            f"{name} 的 property getter/setter 必须成对保留在原属主 mixin"
        )

    expected = {
        "__init__", "_context", "_tabs", "_active_target_id", "_consoleLog",
        "_contextForOwner", "_evictContextOverflow", "_dropOwnerState",
        "ensureOwnerSession", "_recordConsoleFor", "_recordConsole",
        "_attachConsoleListener", "_attachDialogListener", "capabilities", "_page",
        "_register_tab", "_check_active_generation", "_invalidateActiveTabFacts",
        "_active_generation", "open_target", "list_targets", "switch_target",
        "close_target", "dom_snapshot", "_resolveRefTarget", "_refLocator",
        "_verifyRefTarget", "click_ref", "fill_ref", "click_role", "fill_role",
        "hover_role", "select_role", "check_role", "cookies", "storage",
        "console_messages", "_artifactStem", "print_pdf", "download_file",
        "drag_role", "upload_files", "_launchBrowser", "initialize", "navigate", "screenshot",
        "click", "type_text", "extract_text", "extract_links", "go_back",
        "go_forward", "reload_page", "wait_for", "scroll_by", "press_key",
        "execute_js", "snapshot", "close",
    }
    assert set(owners) == expected, (
        f"迁移面漂移：缺失={sorted(expected - set(owners))}，"
        f"多出={sorted(set(owners) - expected)}"
    )


def testPlaywrightBackendMroAndAbstractMethodsAreClosed() -> None:
    module = importlib.import_module("neurova.computer_use.browser_manager")
    cls = module.PlaywrightBackend
    assert [base.__name__ for base in cls.__bases__] == [*MIXIN_NAMES, "BrowserBackend"]
    assert not cls.__abstractmethods__, f"仍有未实现抽象方法：{cls.__abstractmethods__}"


def testSplitModulesDoNotImportFacadeOrCamofoxAtModuleLevel() -> None:
    for moduleName in SPLIT_MODULES:
        tree = ast.parse((MODULE_DIR / f"{moduleName}.py").read_text(encoding="utf-8"))
        for node in tree.body:
            imported = []
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = [node.module or "", *[alias.name for alias in node.names]]
            for target in imported:
                assert "browser_manager" not in target, f"{moduleName} 顶层回指门面：{target}"
                assert "camofox" not in target, f"{moduleName} 顶层耦合 camofox：{target}"


def testOriginalSymbolsRemainExplicitlyReexported() -> None:
    module = importlib.import_module("neurova.computer_use.browser_manager")
    contract = importlib.import_module("neurova.computer_use.browser_contract")
    snapshot = importlib.import_module("neurova.computer_use.browser_snapshot")
    for name in (
        "BrowserResult", "BrowserBackend", "resolveBrowserOwnerKey",
        "DEFAULT_BROWSER_CONFIG", "EMPTY_SNAPSHOT_MARKER", "EMPTY_SNAPSHOT_ERROR",
        "NO_ACTIVE_TAB_MARKER", "BROWSER_NOT_STARTED_MARKER",
        "NO_ACTIVE_TAB_ERROR", "BROWSER_NOT_STARTED_ERROR",
    ):
        assert getattr(module, name) is getattr(contract, name), f"旧契约导入面漂移：{name}"
    for name in (
        "RefTarget", "parseRefLine", "refFromLine", "annotateSnapshotRefs",
        "SnapshotBudget", "applySnapshotBudget", "SnapshotFold",
        "snapshotActionableCandidates", "snapshotFillableCandidates", "foldSnapshotTree",
    ):
        assert getattr(module, name) is getattr(snapshot, name), f"旧快照导入面漂移：{name}"
    for name in (
        "BrowserManager", "PlaywrightBackend", "DialogHandler", "BrowserSupervisor",
        "ScraplingBackend", "ScraplingSpiderTool", "get_browser_manager",
        "reset_browser_manager",
    ):
        assert hasattr(module, name), f"旧公共符号缺失：{name}"
