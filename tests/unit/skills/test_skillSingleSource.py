"""§4.4 技能体系单源守卫（R6/R7/R8）。

审计 §4.4：Skill 三份定义并存、skill_system 与 skills 双服务面并存、
32+ 顶层死模型块、compat 适配层为双对象模型兜底。

本文件钉住收口后的唯一形态：
- 唯一 `Skill` 定义在 `neurova/skills/models.py`，同时承载 manifest 与运行时执行面；
- 运行时注册表/事件/结果/工具序列统一归 `neurova/skills`，`skill_system` 整包退役；
- 记忆层影子 `Skill` 与 models.py 死模型块删除；
- `skill_system.compat` / `unpack_skill` 退役，schema 转换归 `skills.tool_schema`；
- 生产源码不再引用旧包。
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
from pathlib import Path

import pytest

from tests import ast_scan

REPO_ROOT = Path(__file__).resolve().parents[3]
NEUROVA = REPO_ROOT / "neurova"
MODELS_FILE = NEUROVA / "skills" / "models.py"
LEGACY_PACKAGE = NEUROVA / "skill_system"

DEAD_MODEL_NAMES = {
    "SkillVersion",
    "SkillDependency",
    "SkillParameter",
    "SkillOutput",
    "SkillRequirement",
    "SkillConflict",
    "SkillRecommendation",
    "SkillExecutionResult",
    "SkillSearchResult",
    "SkillInstallResult",
    "SkillMarketResult",
    "SkillUpdateResult",
    "SkillUninstallResult",
    "SkillEnableResult",
    "SkillDisableResult",
    "SkillVerifyResult",
    "SkillPublishResult",
    "SkillDependencyResult",
    "SkillConflictResult",
    "SkillRecommendationResult",
    "SkillMarketplaceStats",
    "SkillSearchStats",
    "SkillInstallStats",
    "SkillUpdateStats",
    "SkillUninstallStats",
    "SkillEnableStats",
    "SkillDisableStats",
    "SkillVerifyStats",
    "SkillPublishStats",
    "SkillDependencyStats",
    "SkillConflictStats",
    "SkillRecommendationStats",
    "SkillExecutionStats",
    "OptimizationGoal",
    "SkillGenerationResult",
    "SkillRefinementResult",
    "SkillValidationResult",
    "ProjectAnalysisResult",
    "ExtractedSkill",
    "SkillPackage",
    "PromptAnalysis",
    "OptimizedPrompt",
    "VariantTestResults",
}


def _topLevelClassNames(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {node.name for node in tree.body if isinstance(node, ast.ClassDef)}


def _productionSkillClassDefs() -> list[str]:
    refs = ast_scan.sourceRefsUnder(NEUROVA, ".py", hints=("class Skill",))
    assert len(refs) > 5, f"扫描面现读 {len(refs)} 档（根/预筛写错时零命中不算干净）"
    found: list[str] = []
    for ref in refs:
        tree = ast_scan.parseSource(ref.code, filename=str(ref.path))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "Skill":
                found.append(ref.path.relative_to(NEUROVA).as_posix())
    return found


def testLegacySkillSystemPackageIsRetired():
    assert not LEGACY_PACKAGE.exists(), "neurova/skill_system/ 仍在：旧技能服务面未退役"
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.skill_system")


def testMemoryLayerShadowSkillIsRetired():
    from neurova.cognitive_layers.memory_layer import models as memory_models

    assert not hasattr(memory_models, "Skill"), (
        "记忆层 Skill 影子模型仍在；技能画像/统计已归 skills.Skill 与 SkillService")
    assert "Skill" not in _topLevelClassNames(
        NEUROVA / "cognitive_layers" / "memory_layer" / "models.py"
    )


def testOnlyOneSkillClassDefinitionExistsInProduction():
    defs = _productionSkillClassDefs()
    assert defs == ["skills/models.py"], (
        f"生产源码里的 Skill 类定义必须唯一在 skills/models.py，实得 {defs}")


def testDeadModelBlockRemovedFromModels():
    remaining = _topLevelClassNames(MODELS_FILE) & DEAD_MODEL_NAMES
    assert not remaining, f"models.py 仍残留零引用死模型类：{sorted(remaining)}"


def testCanonicalSkillCarriesManifestAndRuntimeContract():
    from neurova.skills.models import Skill, SkillResult, SkillSource, SkillStatus

    skill = Skill(
        id="ledger-id",
        name="runtime-tool",
        description="描述",
        version="2.1.0",
        source=SkillSource.BUILTIN,
        config={"tool_sequence": [{"tool": "echo", "params": {}}]},
        parameters={"q": {"type": "string"}},
        tags=["t1"],
        category="utility",
        usage_count=3,
        success_rate=0.75,
    )
    assert skill.id == "ledger-id" and skill.skill_id == "ledger-id"
    assert skill.name == "runtime-tool" and skill.description == "描述"
    assert skill.status is SkillStatus.ACTIVE
    assert skill.version == "2.1.0" and skill.source is SkillSource.BUILTIN
    assert skill.config["tool_sequence"][0]["tool"] == "echo"
    assert skill.parameters == {"q": {"type": "string"}}
    assert skill.tags == ["t1"] and skill.category == "utility"
    assert skill.usage_count == 3 and skill.success_rate == 0.75
    with pytest.raises(NotImplementedError):
        asyncio.run(skill.execute({}, {}))

    # SkillResult 运行层 data 与执行层 output 收口到同一份存储，不得两份类。
    result = SkillResult(success=True, output={"ok": True}, execution_time=0.5)
    assert result.data == {"ok": True} and result.output == {"ok": True}
    result.output = {"ok": False}
    assert result.data == {"ok": False}

    from neurova.skills.executor import SkillResult as ExecutorSkillResult

    assert ExecutorSkillResult is SkillResult, "executor 层与运行层 SkillResult 未合并"


def testRuntimeCarrierLivesInsideSkillsPackage():
    import neurova.skills.runtime as runtime
    from neurova.skills.events import SkillEvent
    from neurova.skills.executor import ExecutorBackedSkill
    from neurova.skills.models import Skill, SkillResult, SkillStatus

    assert inspect.getmodule(runtime.SkillRegistry) is runtime
    assert inspect.getmodule(SkillEvent).__name__ == "neurova.skills.events"
    assert inspect.getmodule(Skill).__name__ == "neurova.skills.models"
    assert inspect.getmodule(SkillResult).__name__ == "neurova.skills.models"
    assert inspect.getmodule(SkillStatus).__name__ == "neurova.skills.models"
    assert issubclass(ExecutorBackedSkill, Skill)
    assert issubclass(runtime.ToolSequenceSkill, Skill)

    registry = runtime.SkillRegistry()
    assert isinstance(registry.list_skills(), list)
    assert callable(runtime.create_default_skills)
    assert callable(runtime.get_skill_registry)
    assert callable(runtime.registered_collision_count)
    assert runtime.SkillEvent is SkillEvent


def testToolSchemaSingleSourceAndCompatRetired():
    assert not (LEGACY_PACKAGE / "compat.py").exists(), "旧 compat 适配层仍在"
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.skill_system.compat")

    from neurova.skills.models import Skill
    from neurova.skills.tool_schema import skillToToolSchema

    skill = Skill(name="probe", description="探针", config={
        "parameters_schema": {"q": {"type": "string", "required": True, "description": "查询"}},
    })
    schema = skillToToolSchema(skill)
    assert schema["function"]["name"] == "probe"
    assert schema["function"]["parameters"]["required"] == ["q"]
    assert not hasattr(importlib.import_module("neurova.skills.skill_contract"), "unpack_skill")


def testNoProductionImportsLegacySkillSystem():
    refs = ast_scan.sourceRefsUnder(NEUROVA, ".py", hints=("skill_system",))
    assert len(refs) > 3, f"扫描面现读 {len(refs)} 档（根/预筛写错时零命中不算干净）"
    offenders: list[str] = []
    for ref in refs:
        tree = ast_scan.parseSource(ref.code, filename=str(ref.path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "neurova.skill_system" or node.module.startswith("neurova.skill_system."):
                    offenders.append(f"{ref.path.relative_to(NEUROVA)}:{node.lineno}:{node.module}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "neurova.skill_system" or alias.name.startswith("neurova.skill_system."):
                        offenders.append(f"{ref.path.relative_to(NEUROVA)}:{node.lineno}:{alias.name}")
    assert not offenders, f"生产源码仍引用已退役的 skill_system：{offenders[:20]}"


def testNoUnpackSkillAdapterRemains():
    surface = ast_scan.filesUnder(NEUROVA, ".py")
    assert len(surface) > 500, f"扫描面现读 {len(surface)} 档（根写错时零命中不算干净）"
    refs = ast_scan.sourceRefsUnder(NEUROVA, ".py", hints=("unpack_skill",))
    offenders: list[str] = []
    for ref in refs:
        for lineno, line in enumerate(ref.code.splitlines(), 1):
            if "unpack_skill" in line:
                offenders.append(f"{ref.path.relative_to(NEUROVA)}:{lineno}")
    assert not offenders, f"已退役的 unpack_skill 适配残留：{offenders[:20]}"
