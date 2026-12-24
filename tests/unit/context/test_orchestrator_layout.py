# -*- coding: utf-8 -*-
"""ContextOrchestrator façade 与尺寸棘轮契约。"""
from importlib import import_module
import ast
import inspect
import json
from pathlib import Path
import textwrap


REPO_ROOT = Path(__file__).resolve().parents[3]
BASELINE_PATH = REPO_ROOT / "tests/unit/agent/pipeline_size_baseline.json"
ORCHESTRATOR_PATH = REPO_ROOT / "neurova/context/orchestrator.py"


def _lastSize():
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    return int(baseline["history"][-1]["orchestrator"])


def testPublicClassRetainsOriginalNameAndOwner():
    module = import_module("neurova.context.orchestrator")
    assert module.ContextOrchestrator.__name__ == "ContextOrchestrator"
    assert module.ContextOrchestrator.__module__ == "neurova.context.orchestrator"


def testBuildContextSignatureStays():
    method = import_module("neurova.context.orchestrator").ContextOrchestrator.build_context
    assert tuple(inspect.signature(method).parameters) == (
        "self", "user_input", "tool_memory_result", "auto_execute_result",
        "tool_decision", "experience_items", "relevant_memories", "session_context",
        "crystallized_patterns", "voice_context", "citation_registry", "chat_collab",
        "chat_room_id", "chat_channel_group", "chat_channel", "chat_group_id",
        "retrieval_guidance", "pinned_view", "loadout_blocks",
    )


def testFacadeSizeNeverRaises():
    current = len(ORCHESTRATOR_PATH.read_text(encoding="utf-8").splitlines())
    assert current <= _lastSize()


def testToolSymbolsHaveSingleOwner():
    facade = import_module("neurova.context.orchestrator")
    owner = import_module("neurova.context.orchestrator_tools")
    assert facade.render_tools_description is owner.render_tools_description
    assert facade.get_tool_call_format_hint is owner.get_tool_call_format_hint
    assert facade._build_tools_for_llm is owner._build_tools_for_llm
    assert facade._VECTOR_CACHES is owner._VECTOR_CACHES
    for name in (
        "_apply_tool_lifecycle",
        "_browserCapabilitySection",
        "_apply_visibility_gate",
        "_apply_member_allowlist",
        "_apply_tool_search_compaction",
    ):
        method = getattr(facade.ContextOrchestrator, name)
        assert method.__module__ == "neurova.context.orchestrator_tools"
        assert getattr(owner.ContextToolsMixin, name) is method


def testBuildContextMovesButSignatureStays():
    facade = import_module("neurova.context.orchestrator")
    assembly = import_module("neurova.context.orchestrator_assembly")
    assert facade.ContextOrchestrator.build_context.__module__ == "neurova.context.orchestrator_assembly"
    assert facade.ContextOrchestrator.__init__.__module__ == "neurova.context.orchestrator"
    assert facade.ContextOrchestrator.build_context is assembly.ContextAssemblyMixin.build_context


def testBuildContextIsSplitWithoutChangingSectionOrder():
    mixin = import_module("neurova.context.orchestrator_assembly").ContextAssemblyMixin
    # A12-01：build_context 为任务级会话覆盖包装，主体步骤在 _buildContextWithTurn。
    source = inspect.getsource(getattr(mixin, "_buildContextWithTurn", mixin.build_context))
    assert len(source.splitlines()) <= 160
    tree = ast.parse(textwrap.dedent(source))
    expectedCalls = [
        "_buildSystemSections", "_archivePoolInputs", "_assemblePoolWindow",
        "_collectPoolBlocks", "_drawPoolHistory", "_appendPoolEnvelope",
        "_finishContext", "_buildCandidatePool", "_finishContext", "_finishContext",
    ]
    calls = [
        node.func.attr for node in sorted(
            (
                node for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "self"
                and node.func.attr in expectedCalls
            ),
            key=lambda node: node.lineno,
        )
    ]
    assert calls == expectedCalls, calls
    assert "noteContextTurn" in source
    systemSource = inspect.getsource(mixin._buildSystemSections)
    assert systemSource.index("get_tools_description") < systemSource.index("defaultSystemPipeline")
    assert "archiveBatch" in inspect.getsource(mixin._archivePoolInputs)
    assert "_apply_window_budget" in inspect.getsource(mixin._assemblePoolWindow)


def testContextDomainsHaveSeparateOwners():
    facade = import_module("neurova.context.orchestrator")
    reflection = import_module("neurova.context.orchestrator_reflection")
    prompt = import_module("neurova.context.orchestrator_prompt")
    runtime = import_module("neurova.context.orchestrator_runtime")
    for name in ("dedupe_experience_sources", "select_reflection_logs", "mark_injected_logs"):
        assert getattr(facade, name) is getattr(reflection, name)
    for name in (
        "_finishContext", "_accountReflectionInjection", "_reflectionMissStreaks",
        "_reflectionLesson", "_windowChunkIdentity", "_windowChunkHash",
        "_archive_conversation_to_pool", "_buildRecentTurnsAnchor",
        "_dualChannelEnabled", "_historyRowBody",
    ):
        assert getattr(facade.ContextOrchestrator, name) is getattr(reflection.ContextReflectionMixin, name)
    for name in (
        "_analyze_user_emotion", "_collect_pending_questions",
        "_liveConstitutionRulesText", "_livePersonalityTraitsText",
        "_workspace_docs_section", "_resolve_recall_flag", "_skill_catalog_section",
        "build_system_prompt", "_get_local_timezone_name",
    ):
        assert getattr(facade.ContextOrchestrator, name) is getattr(prompt.ContextPromptMixin, name)
    for name in (
        "_emptyContextHealth", "_contextHealthSlot", "_recordTurnIdentity",
        "_foldIntegrityEmptyReport", "_buildLedgerDb", "_buildSummarizer",
        "_retryContextAssemblies", "get_context_health", "noteRestoreVerification",
        "_foldedHashes", "_resolveTurnSessionId", "_noteIdentitylessTurn",
        "init_context_system", "shutdownContextSystem", "mark_last_view_seen",
        "get_ledger_db",
    ):
        assert getattr(facade.ContextOrchestrator, name) is getattr(runtime.ContextRuntimeMixin, name)


def testBudgetAndFoldHaveSeparateOwners():
    facade = import_module("neurova.context.orchestrator")
    budget = import_module("neurova.context.orchestrator_budget")
    fold = import_module("neurova.context.orchestrator_fold")
    window = import_module("neurova.context.orchestrator_window")
    assert facade._foldRecallWindowTurnsForShape is fold._foldRecallWindowTurnsForShape
    assert facade.ContextOrchestrator._retrievalBudget.__module__ == "neurova.context.orchestrator_budget"
    assert facade.ContextOrchestrator.manual_compact.__module__ == "neurova.context.orchestrator_fold"
    assert facade.ContextOrchestrator._apply_window_budget.__module__ == "neurova.context.orchestrator_window"
    for name in (
        "_tool_placeholder", "_toolPayloadTrigger", "_recordToolTurnReadout",
        "_refreshToolRows", "_modelContextStats", "_clear_old_tool_results",
        "_resolveRecallFloor", "_ENVELOPE_MIN_TOKENS", "_retrievalBudget",
        "_envelopeBudget", "_effectiveWindowBudget", "_cacheAdaptiveFoldTarget",
        "_poolEconomicsAllows", "_poolEconomicsEnabled", "_resolve_window_token_budget",
        "_envelopeFixedTokens", "_compute_window_budget", "_build_window_summarizer",
        "_resolve_auto_compact_hard_limit",
    ):
        assert inspect.getattr_static(facade.ContextOrchestrator, name) is inspect.getattr_static(budget.ContextBudgetMixin, name)
    for name in (
        "_advanceFoldGeneration", "_inlineCoversRef", "_withCoversRef",
        "_assembleResolutionLadder", "foldRollupWorker", "_commitRollupSummary",
        "_window_cache_slot", "_noteFoldRecallEvent", "_persistFoldBaseline",
        "_restoreFoldBaseline", "_renderFrozenHead", "_frozenView",
        "_recordFoldTriggerReadout", "foldTriggerBaseline", "manual_compact",
        "_foldedRefReceipt",
    ):
        assert inspect.getattr_static(facade.ContextOrchestrator, name) is inspect.getattr_static(fold.ContextFoldMixin, name)
    for name in (
        "_apply_window_budget", "_phaseSuppressionSignal", "_stuckSuppressionSignal",
        "_resolveProviderFamily", "_cacheBreakEvenSignal", "_activeLessonMetas",
        "_softProtectFoldSource", "_recordFoldSuppression", "_latestReflectionCursor",
        "_refreshReflectionWatermark", "_capFoldBudgetByReflection",
    ):
        assert inspect.getattr_static(facade.ContextOrchestrator, name) is inspect.getattr_static(window.ContextWindowMixin, name)


def testToolFacadePatchStillReachesRealBuilder():
    import asyncio
    from unittest.mock import AsyncMock

    facade = import_module("neurova.context.orchestrator")
    orchestrator = facade.ContextOrchestrator.__new__(facade.ContextOrchestrator)
    tools = [{"type": "function", "function": {"name": "memory_search"}}]
    original = facade._build_tools_for_llm
    facade._build_tools_for_llm = AsyncMock(return_value=tools)
    try:
        assert asyncio.run(orchestrator.build_tools_for_llm()) == tools
        facade._build_tools_for_llm.assert_awaited_once_with(orchestrator)
    finally:
        facade._build_tools_for_llm = original
