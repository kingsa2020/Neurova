"""工作流正式执行入口，验证依赖注入、结果序列化与音频持久化。"""
import asyncio
from pathlib import Path
from types import SimpleNamespace
import wave

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints import neurflow_api
from neurova.collaboration.neurflow.drama_nodes import register_drama_nodes
from neurova.collaboration.neurflow.models import WorkflowDefinition, WorkflowEdge, WorkflowNode, WorkflowStatus
from neurova.collaboration.neurflow.node_registry import get_node_registry
from neurova.collaboration.neurflow.storage import NeurflowStorage
from neurova.tts.manager import TTSConfig, TTSManager


def testSpeechThroughWorkflowEntry(tmp_path, monkeypatch):
    from neurova.llm.generators import runtime

    monkeypatch.setattr(runtime, "GENERATION_OUTPUT_DIR", tmp_path)
    storage = NeurflowStorage(str(tmp_path / "speech.db"))
    monkeypatch.setattr(neurflow_api, "_get_storage", lambda: storage)
    speech = TTSManager(TTSConfig(engine="mock", fallback_chain=["mock"], lazy_release=False))
    assert asyncio.run(speech.initialize())
    agent = SimpleNamespace(tts_manager=speech, memory_manager=object(), crystallizer=object(),
                            context_orchestrator=SimpleNamespace(context_pool=object()))
    monkeypatch.setattr(neurflow_api, "get_agent_instance", lambda agentId: agent)
    registry = get_node_registry()
    registry.ensure_builtin()
    register_drama_nodes(registry)
    specs = [("start", {}), ("tts", {"text": "语音检查"}),
             ("voice-over", {"lines": "旁白检查"}), ("end", {})]
    workflow = WorkflowDefinition(
        id="speech", name="语音检查", description="", version="1.0", status=WorkflowStatus.DRAFT,
        variables=[], tags=[],
        category="general", author="test", created_at=1, updated_at=1,
        nodes=[WorkflowNode(id=k, type="builtin:" + k, position={"x": i, "y": 0}, config=c)
               for i, (k, c) in enumerate(specs)],
        edges=[WorkflowEdge(id=str(i), source=a[0], target=b[0])
               for i, (a, b) in enumerate(zip(specs, specs[1:]))],
    )
    storage.save_workflow(workflow, user_id="test")
    app = FastAPI()
    app.include_router(neurflow_api.router)
    for dep in (neurflow_api.get_current_user, neurflow_api.get_current_user_or_default):
        app.dependency_overrides[dep] = lambda: {"user_id": "test", "role": "user"}
    try:
        with TestClient(app) as client:
            response = client.post("/workflows/speech/execute", json={"inputs": {}})
            assert response.status_code == 200
            run = response.json()["instance"]
            assert run["status"] == "completed", run["error"]
            outputs = run["node_results"]
            audio = outputs["tts"]["output"]
            narration = outputs["voice-over"]["output"]
            assert narration["audio_status"] == "complete"
            assert len(narration["audio_paths"]) == 1
            for item in (audio, narration["audio_paths"][0]):
                with wave.open(item["path"], "rb") as stream:
                    assert stream.getnframes() > 0
                assert item["url"].endswith(Path(item["path"]).name)
            step = client.post("/workflows/speech/step-run", json={"node_id": "tts"})
            assert step.json()["data"]["status"] == "success"
    finally:
        asyncio.run(speech.shutdown())


@pytest.mark.asyncio
async def testEmotionQueryRejectsInvalidFilter():
    from neurova.collaboration.neurflow.builtin import exec_emotion
    from neurova.cognitive_layers.memory_layer.modules.emotion_module import (
        EmotionModule, EmotionState, EmotionType,
    )

    module = EmotionModule(db_path=None)
    module.set_emotion("joyful", EmotionState(EmotionType.JOY, 0.8, 0.5, 0.5))
    ctx = {"emotion_module": module}
    for query, expected in [({}, ["joyful"]), ({"emotion_type": "joy"}, ["joyful"]),
                            ({"emotion_type": "anger"}, [])]:
        result = await exec_emotion({"mode": "query", **query}, ctx)
        assert result["status"] == "success" and result["output"] == expected
    for invalid in ("jyo", 0):
        result = await exec_emotion({"mode": "query", "emotion_type": invalid}, ctx)
        assert result["status"] == "failed"
        assert result["output"] is None and "emotion_type" in result["error"]
    assert (await exec_emotion({"mode": "query"}, {}))["status"] == "failed"
