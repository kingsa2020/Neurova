# -*- coding: utf-8 -*-
"""SwarmManager façade 尺寸、方法归属与单一运行态契约。"""
from __future__ import annotations

import ast
from importlib import import_module
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
AGENT_ROOT = REPO_ROOT / "neurova" / "agent"
FACADE_PATH = AGENT_ROOT / "swarm.py"

LAYOUT = {
    "swarm_lifecycle": ("SwarmLifecycleMixin", {
        "status", "list_active", "list_all", "_runLineage", "_logRunEvent",
        "runEvents", "memberSurface", "settleIdleRuns", "settleIdleRunsNow",
        "_scheduleSettleBoost", "_settleBoostTick", "runFrames",
        "reconcileRunFromEvents", "pendingBackgroundForSession", "integrationReport",
        "_registerRunQueue", "runQueueSnapshot", "setRunQueuePriority",
        "cancelQueuedRun", "editRunTask",
    }),
    "swarm_team_dispatch": ("SwarmTeamDispatchMixin", {
        "dispatchTeam", "_dispatchTeamInner", "_resolveTeamMember", "_autoBackgroundSeconds",
    }),
    "swarm_candidates": ("SwarmCandidatesMixin", {
        "_submitResultCandidate", "_notifyRoomCandidateSafe", "_rejectCandidateForRun",
        "_patchTargetFromTaskUnit", "_proposeExternalPatchForRun", "_mergeCandidateForRun",
        "_approveMerge", "applyRoomCandidateAction", "candidateRecordsForRuns",
    }),
    "swarm_dependencies": ("SwarmDependenciesMixin", {
        "_depSatisfied", "_settleDependencies", "_cancelBlockedRetry",
        "_scheduleBlockedRetry", "_promoteBlockedIfReady", "_launchRun", "_failBlocked",
    }),
    "swarm_run_control": ("SwarmRunControlMixin", {
        "cancelRun", "_cancelRunInner", "_cancelExternalMember", "rollbackSubagent",
        "_rollbackSubagentInner", "updateSubagent", "_updateSubagentInner",
        "resumeFinishedRun", "_memberExecutorCaps", "_executorProfileFor",
        "_resumeTargetProfile", "_rosterMemberOverride", "_teamTenantId",
        "_initiatorIsPlatformAdmin", "_resumeRejectReason", "_buildResumeHandoff",
    }),
    "swarm_governance": ("SwarmGovernanceMixin", {
        "_effective_max_depth", "_effectiveRuntimeBudget", "_count_active",
        "_quota_snapshot", "_rejection", "_governance_enabled", "_resourceRejectionLocked",
        "_resourceRejection", "_tryReserveRun", "_registerReservedRun", "_resolve_model_name",
        "_model_cooldown_remaining", "_over_budget", "_release_slot", "_runLeaseBoard",
        "_reapStaleRunSlots", "_forget_task", "_evict_finished_runs", "_resolve_agent",
        "_externalAgentsEnabled", "_currentTenantId", "_resolveExternalMember",
        "_attachExternalProcessPool", "_releaseExternalAdapter",
    }),
    "swarm_execution": ("SwarmExecutionMixin", {
        "_execute", "_stallFirstSeconds", "_stallCapSeconds", "_stallWatchdog",
        "_notifyStallMail", "_traceEnabled", "_startMemberTrace", "_endMemberTrace",
        "_subagentAccountingUserId", "_bindMemberCostContext", "_restoreCostContext",
        "_run_member", "_extract_text", "_partialHandback", "_make_emitter", "_broadcast",
    }),
    "swarm_delivery": ("SwarmDeliveryMixin", {
        "_archive_to_pool", "_uplinkEnvelope", "_notifyParentMail", "pushParentMail",
        "_deliveryCatchUp", "recordEscalation", "recordSubmittedResult",
    }),
}

EXPECTED_BASES = [owner for owner, _methods in LAYOUT.values()]
FACADE_METHODS = {"__init__", "spawn", "getRunByMemberSession"}


def _classMethods(path: Path, className: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    owner = next(node for node in tree.body
                 if isinstance(node, ast.ClassDef) and node.name == className)
    return {node.name for node in owner.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def testFacadeStaysUnderArchitectureHardCap():
    current = len(FACADE_PATH.read_text(encoding="utf-8").splitlines())
    assert current <= 3000, f"swarm.py façade 现有 {current} 行，硬上限为 3000"


def testDomainMethodsHaveExactlyOneDeclaredOwner():
    for moduleName, (className, expected) in LAYOUT.items():
        path = AGENT_ROOT / f"{moduleName}.py"
        assert path.is_file(), f"缺少领域模块：{path}"
        actual = _classMethods(path, className)
        assert expected <= actual, (
            f"{moduleName}.{className} 缺少方法：{sorted(expected - actual)}"
        )
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owner = next(node for node in tree.body
                     if isinstance(node, ast.ClassDef) and node.name == className)
        assert all(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                   or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
                   for node in owner.body), f"{moduleName} mixin 不得自持第二份状态"


def testMethodsDoNotRemainOrDuplicateOnOtherOwners():
    expected = set().union(*(methods for _owner, methods in LAYOUT.values()))
    facadeMethods = _classMethods(FACADE_PATH, "SwarmManager")
    assert facadeMethods == FACADE_METHODS, (
        f"façade 方法归属漂移：实得 {sorted(facadeMethods)}"
    )
    occurrences: dict[str, list[str]] = {}
    for path in AGENT_ROOT.glob("swarm*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if not isinstance(node, ast.ClassDef):
                continue
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    occurrences.setdefault(method.name, []).append(f"{path.name}::{node.name}")
    duplicates = {name: owners for name, owners in occurrences.items()
                  if name in expected and len(owners) != 1}
    assert not duplicates, f"迁移方法存在缺失或重复 owner：{duplicates}"


def testFacadeMroResolvesWithRuntimeAsSingleFacilitySource():
    tree = ast.parse(FACADE_PATH.read_text(encoding="utf-8"))
    manager = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == "SwarmManager")
    bases = [node.id for node in manager.bases if isinstance(node, ast.Name)]
    assert bases == EXPECTED_BASES, f"SwarmManager MRO 基类顺序漂移：{bases}"

    facade = import_module("neurova.agent.swarm")
    runtime = import_module("neurova.agent.swarm_runtime")
    assert facade.SwarmManager.__mro__[1:1 + len(EXPECTED_BASES)] == tuple(
        getattr(import_module(f"neurova.agent.{moduleName}"), className)
        for moduleName, (className, _methods) in LAYOUT.items()
    )
    for name in ("_eventStore", "_receiptConnection", "_handoffTokenCap", "_mailOutbox",
                 "_runQueue", "currentSubagentId", "set_subagent_depth"):
        assert getattr(facade, name) is getattr(runtime, name), (
            f"façade 重导出 {name} 时必须指向 runtime 的唯一事实源"
        )
    for moduleName, name in (
        ("swarm_lifecycle", "_eventStore"),
        ("swarm_team_dispatch", "_receiptConnection"),
        ("swarm_run_control", "_handoffTokenCap"),
        ("swarm_delivery", "_mailOutbox"),
    ):
        owner = import_module(f"neurova.agent.{moduleName}")
        assert getattr(owner, name) is getattr(runtime, name), (
            f"{moduleName} 的 {name} 不得复制或包装 runtime 设施"
        )


def testRunContainersAreCreatedOnlyByRealInitializer():
    facade = import_module("neurova.agent.swarm")
    code = facade.SwarmManager.__init__.__code__
    for container in ("_runs", "_tasks", "_blocked", "_candidates", "_model_active",
                      "_externalAdapters", "_adapterCloseTasks", "_lock"):
        assert container in code.co_names, f"真实 __init__ 未创建运行态容器 {container}"
