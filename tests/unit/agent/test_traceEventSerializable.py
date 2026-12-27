# -*- coding: utf-8 -*-
"""轨迹落盘可序列化回归。

线上每轮必现 `trace_recorder: Failed to save trace ...: Object of type bytes
is not JSON serializable`。根因在生产侧把非 JSON 可序列化对象塞进了轨迹：

1. `chat_finalization` 把 `ctx.result`（含 TTS 的 `audio_data` bytes）原样写进
   `output_end` 事件；
2. `chat_lifecycle` 把 `ctx.metadata`（含流式 `event_emitter` 可调用对象）原样
   传给 `start_trace`。

两处都应在写入轨迹的那一层产出可序列化的视图，而不是让 save_trace 吞错。
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from neurova.agent.chat_context import ChatContext
from neurova.agent.chat_pipeline import ChatPipeline
from neurova.core import trace_recorder as TR


@pytest.fixture()
def recorder(tmp_path):
    savedInst, savedInit = TR.TrajectoryRecorder._instance, TR.TrajectoryRecorder._initialized
    TR.TrajectoryRecorder._instance = None
    TR.TrajectoryRecorder._initialized = False
    rec = TR.get_trajectory_recorder()
    rec._storage_dir = tmp_path / "trajectories"
    rec._storage_dir.mkdir(parents=True, exist_ok=True)
    rec._saved_traces = []
    yield rec
    TR.TrajectoryRecorder._instance = savedInst
    TR.TrajectoryRecorder._initialized = savedInit


def _traceFile(rec, userId, agentId, sessionId, traceId):
    return rec._storage_dir / userId / agentId / sessionId / f"{traceId}.json"


@pytest.mark.asyncio
async def test_outputEnd_result_withAudioBytes_stillSavesTrace(recorder):
    """output_end 事件不得携带音频 bytes（改为记录字节数），轨迹必须能落盘。"""
    audioBytes = b"\x00\x01\x02" * 10
    agent = MagicMock()
    agent.config = SimpleNamespace(agent_id="a1", llm_config=SimpleNamespace(model="m1"))
    agent._trajectory_recorder = recorder
    agent.checkpoints_enabled = False
    agent.memory_agent = MagicMock()
    agent.trace_manager = None
    agent.current_reasoning = None
    agent.get_tool_messages_snapshot = MagicMock(return_value=[])
    agent.post_chat_pipeline = MagicMock()
    agent.post_chat_pipeline.process = AsyncMock(return_value={
        "actual_session_id": "s1",
        "audio_path": "tts.wav",
        "audio_data": audioBytes,
        "cognitive_score": 0.5,
        "proactive_question": None,
    })
    pipeline = ChatPipeline.__new__(ChatPipeline)
    pipeline._agent = agent

    tid = recorder.start_trace(session_id="s1", agent_id="a1", user_id="u1")
    ctx = ChatContext(
        user_input="hi", reply="hello", session_id="s1",
        caller_provided_history=True, trace_id=tid, metadata={},
    )
    await pipeline._step_post_processing(ctx)

    path = _traceFile(recorder, "u1", "a1", "s1", tid)
    assert path.is_file(), "轨迹未能落盘（json.dumps 仍被 audio_data bytes 卡住）"
    data = json.loads(path.read_text(encoding="utf-8"))
    events = [e for s in data["spans"].values() for e in s.get("events", [])]
    out = [e for e in events if e.get("event_type") == "output_end"]
    assert out, "output_end 事件缺失"
    result = out[0]["data"]["result"]
    assert "audio_data" not in result, "轨迹事件不得携带音频原始 bytes"
    assert result.get("audio_bytes") == len(audioBytes)


@pytest.mark.asyncio
async def test_activityTracking_metadata_withCallable_savesTrace(recorder):
    """start_trace 的 metadata 不得带可调用对象（event_emitter 回调）。"""
    agent = MagicMock()
    agent.config = SimpleNamespace(agent_id="a1")
    agent._trajectory_recorder = recorder
    agent.idle_tracker = None
    agent.conversation_history = []
    agent.increment_turn_count = MagicMock()
    pipeline = ChatPipeline.__new__(ChatPipeline)
    pipeline._agent = agent

    ctx = ChatContext(
        user_input="hi", session_id=None, caller_provided_history=True,
        metadata={"user_id": "u1", "event_emitter": lambda *a, **k: None},
    )
    await pipeline._step_activity_tracking(ctx)
    assert ctx.trace_id, "应已启动轨迹"

    saved = recorder.save_trace(ctx.trace_id)
    assert saved, "metadata 含 callable 时轨迹无法落盘"
    data = json.loads(open(saved, encoding="utf-8").read())
    assert "event_emitter" not in (data.get("metadata") or {})
