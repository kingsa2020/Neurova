# -*- coding: utf-8 -*-
"""ChatPipeline façade 与尺寸棘轮契约。"""
from dataclasses import fields
from importlib import import_module
import inspect
import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
BASELINE_PATH = REPO_ROOT / "tests/unit/agent/pipeline_size_baseline.json"
CHAT_PATH = REPO_ROOT / "neurova/agent/chat_pipeline.py"


def _lastSize():
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    return int(baseline["history"][-1]["chat"])


def testPublicTypesRetainOriginalImportPath():
    module = import_module("neurova.agent.chat_pipeline")
    assert module.ChatContext.__name__ == "ChatContext"
    assert module.ChatPipeline.__name__ == "ChatPipeline"
    assert module.ChatPipeline.__module__ == "neurova.agent.chat_pipeline"


def testChatContextFieldsStayStable():
    context = import_module("neurova.agent.chat_pipeline").ChatContext
    assert tuple(field.name for field in fields(context)) == (
        "user_input", "stream", "save_memory", "user_message_persisted", "post_chat_ran",
        "session_id", "metadata", "system_prompt", "enable_tts", "event_emitter", "tool_memory_result",
        "tool_decision", "auto_execute_result", "session_context", "relevant_memories",
        "experience_items", "crystallized_patterns", "context", "trace_id",
        "reasoning_trace_id", "reply", "execution_completed", "caller_provided_history",
        "citation_registry", "writer_claim", "result",
    )


def testCompactionStateStaysOnFacade():
    pipeline = import_module("neurova.agent.chat_pipeline").ChatPipeline
    assert "_compactionCooldowns" in pipeline.__init__.__code__.co_names


def testCompactionStateRemainsOnFacadeButMethodsMove():
    facade = import_module("neurova.agent.chat_pipeline")
    owner = import_module("neurova.agent.chat_compaction")
    pipeline = facade.ChatPipeline
    assert "_compactionCooldowns" in pipeline.__init__.__code__.co_names
    assert pipeline._compactTurnContext.__module__.endswith("chat_compaction")
    assert facade._COOLDOWN_REPLAY_LIMIT is owner._COOLDOWN_REPLAY_LIMIT


def testPreflightOrderAndToolingOwner():
    facade = import_module("neurova.agent.chat_pipeline")
    pipeline = facade.ChatPipeline
    assert pipeline._step_pre_llm_checks.__module__.endswith("chat_preflight")
    assert pipeline._check_nl_synthesis.__module__.endswith("chat_tooling")
    source = inspect.getsource(pipeline._step_pre_llm_checks)
    assert source.index("_check_user_prompt_hooks") < source.index("_check_command_dispatch")


def testPreflightPatchSeamsRemainOnFacade(monkeypatch):
    facade = import_module("neurova.agent.chat_pipeline")
    pipeline = object.__new__(facade.ChatPipeline)
    monkeypatch.setattr(facade, "get_actionability_config", lambda: (False, 20))
    assert pipeline._actionabilityConfig() == (False, 20)
    monkeypatch.setattr(facade, "agentLibrary", lambda agent_id: ("library", agent_id))
    assert pipeline._agentLibrary("agent-1") == ("library", "agent-1")


def testRetrievalResolvesScopeOnce():
    facade = import_module("neurova.agent.chat_pipeline")
    retrieval = import_module("neurova.agent.chat_retrieval")
    knowledge = import_module("neurova.agent.chat_knowledge")
    pipeline = facade.ChatPipeline
    assert pipeline._step_retrieve_and_build_context.__module__.endswith("chat_retrieval")
    assert pipeline._recordKnowledgeCitations.__module__.endswith("chat_knowledge")
    assert facade._is_past_seeking is retrieval._is_past_seeking
    assert not hasattr(facade, "_PAST_SEEKING_PATTERN")
    source = inspect.getsource(pipeline._step_retrieve_and_build_context)
    assert source.count("turnScopeContext(") == 1
    assert "build_context(" in source
    assert knowledge.ChatKnowledgeMixin is not None


def testChatSpineStaysFacadeAndDomainsMove():
    facade = import_module("neurova.agent.chat_pipeline")
    llm = import_module("neurova.agent.chat_llm")
    streaming = import_module("neurova.agent.chat_streaming")
    finalization = import_module("neurova.agent.chat_finalization")
    lifecycle = import_module("neurova.agent.chat_lifecycle")
    pipeline = facade.ChatPipeline
    assert pipeline.execute.__module__ == "neurova.agent.chat_pipeline"
    assert pipeline._execute_steps.__module__ == "neurova.agent.chat_pipeline"
    assert pipeline._call_loop_stream.__module__.endswith("chat_streaming")
    assert pipeline._step_post_processing.__module__.endswith("chat_finalization")
    assert pipeline._restore_session_history.__module__.endswith("chat_lifecycle")
    assert facade._thinking_directive is llm._thinking_directive
    assert facade._recordFinishOutcome is llm._recordFinishOutcome
    assert facade._THINKING_DIRECTIVES is llm._THINKING_DIRECTIVES
    assert facade._TRUNCATED_FINISH_REASONS is llm._TRUNCATED_FINISH_REASONS
    assert streaming.ChatStreamingMixin is not None
    assert finalization.ChatFinalizationMixin is not None
    assert lifecycle.ChatLifecycleMixin is not None


def testFacadeSizeNeverRaises():
    current = len(CHAT_PATH.read_text(encoding="utf-8").splitlines())
    assert current <= _lastSize()


def testAttachmentMethodsMoveWithoutLosingPatchSeam(monkeypatch):
    facade = import_module("neurova.agent.chat_pipeline")
    contextOwner = import_module("neurova.agent.chat_context")
    attachmentOwner = import_module("neurova.agent.chat_attachments")
    pipelineClass = facade.ChatPipeline
    assert facade.ChatContext is contextOwner.ChatContext
    assert facade.ChatContext.__module__ == "neurova.agent.chat_context"
    assert facade.composeUnparseableAttachmentNotice is attachmentOwner.composeUnparseableAttachmentNotice
    assert facade.AUDIO_ATTACHMENT_FILE_TYPES is attachmentOwner.AUDIO_ATTACHMENT_FILE_TYPES
    assert facade.MEDIA_ATTACHMENT_FILE_TYPES is attachmentOwner.MEDIA_ATTACHMENT_FILE_TYPES
    assert facade._visionImagePart is attachmentOwner._visionImagePart
    assert pipelineClass._step_inject_attachments.__module__.endswith("chat_attachments")
    assert pipelineClass._inject_attachments_into_input.__module__.endswith("chat_attachments")
    pipeline = object.__new__(pipelineClass)
    monkeypatch.setattr(pipeline, "_read_attachment_bytes", lambda _fid: b"probe")
    assert pipeline._read_attachment_bytes("fid") == b"probe"
    monkeypatch.setattr(facade, "composeUnparseableAttachmentNotice", lambda **_kwargs: "patched")
    attachment = {"file_id": "file_abc123", "filename": "memory.db", "file_type": "file"}
    text, _ = pipeline._inject_attachments_into_input("看看", [attachment])
    assert "patched" in text
    assert "noticeComposer=self._composeAttachmentNotice" in inspect.getsource(
        pipelineClass._inject_attachments_into_input
    )
