# -*- coding: utf-8 -*-
"""P2-11 守卫：死测/假绿测试/未隔离 live 测试清理后不得回流。

锁定：
1. 依赖不存在模块的 tests/core/test_multi_agent_sleep_manager.py、无断言的
   tests/unit/test_post_simple.py 与占位 tests/unit/test_simple.py 已退役；
   tests/core 清空后从遗留目录迁移清单移除。
2. tests/integration/test_live_conversation.py 打显式 integration_live marker，
   默认跳过（不依赖宿主机是否启动后端），且每个用例有真实断言、不再返回值。
3. AgentSkillManager.search_skill 生产零调用（P2-6），按 R8 退役（不得复活），
   对应单测与架构守卫只保留退役判据。
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LIVE_CONVERSATION = ROOT / "tests" / "integration" / "test_live_conversation.py"
RETIRED_TEST_FILES = (
    "tests/core/test_multi_agent_sleep_manager.py",
    "tests/unit/test_post_simple.py",
    "tests/unit/test_simple.py",
)


def test_deadTestFilesAreRetiredAndLegacyInventoryUpdated():
    for relative in RETIRED_TEST_FILES:
        assert not (ROOT / relative).exists(), f"已退役死测文件被复活：{relative}"
    inventory = json.loads(
        (ROOT / "scripts" / "ci" / "legacy_test_directories.json").read_text(encoding="utf-8")
    )
    assert "tests/core" not in inventory["legacyDirectories"], (
        "tests/core 已无测试文件，遗留目录迁移清单仍登记该目录"
    )


def test_liveConversationCarriesIntegrationLiveMarkerAndRealAssertions():
    text = LIVE_CONVERSATION.read_text(encoding="utf-8")
    assert "pytestmark = pytest.mark.integration_live" in text, (
        "live 对话测试未打显式 integration_live marker"
    )
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "integration_live:" in pyproject, "pyproject.toml 未注册 integration_live marker"

    tree = ast.parse(text)
    test_functions = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]
    assert len(test_functions) >= 5, f"live 对话测试用例数异常：{len(test_functions)}"
    for node in test_functions:
        assert any(isinstance(sub, ast.Assert) for sub in ast.walk(node)), (
            f"live 测试 {node.name} 没有任何真实断言"
        )
        returning = [
            sub
            for sub in ast.walk(node)
            if isinstance(sub, ast.Return) and sub.value is not None
        ]
        assert not returning, f"live 测试 {node.name} 仍返回值（pytest 会忽略）"


def test_liveConversationIsSkippedByDefaultWithoutHostBackend():
    env = os.environ.copy()
    env.pop("NEUROVA_RUN_LIVE_TESTS", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--no-header",
            "-p",
            "no:cacheprovider",
            "tests/integration/test_live_conversation.py",
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert proc.returncode == 0, (
        f"默认跑 live 测试应全部跳过而非依赖宿主机后端：rc={proc.returncode}\n"
        f"{proc.stdout[-1000:]}\n{proc.stderr[-1000:]}"
    )
    assert "skipped" in proc.stdout, (
        f"默认未跳过 integration_live 用例（宿主机后端存在即假绿）：{proc.stdout[-1000:]}"
    )


def test_agentSkillSearchIsRetired():
    from neurova.skills.agent_skill_manager import AgentSkillManager

    assert not hasattr(AgentSkillManager, "search_skill"), (
        "search_skill 已按 P2-6/R8 退役，不得重新出现"
    )
    production = (ROOT / "neurova" / "skills" / "agent_skill_manager.py").read_text(
        encoding="utf-8"
    )
    assert "def search_skill(" not in production
    assert "search_all_markets" not in production

    skill_test = (ROOT / "tests" / "unit" / "skills" / "test_agent_skill_manager.py").read_text(
        encoding="utf-8"
    )
    assert "test_search_skill" not in skill_test
    assert 'hasattr(self.manager, "search_skill")' in skill_test

    architecture_test = (
        ROOT / "tests" / "unit" / "skills" / "test_skill_import_architecture.py"
    ).read_text(encoding="utf-8")
    assert "AgentSkillManager.search_skill" not in architecture_test
    assert "test_search_skill_retired" in architecture_test
