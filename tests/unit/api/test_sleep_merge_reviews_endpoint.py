"""M4 合并复核队列端点：未决项可读，人工裁决后 resolved。"""
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import create_access_token
from neurova.cognitive_layers.memory_layer.sleep import SleepConsolidation


def _authHeaders() -> dict:
    return {"Authorization": "Bearer " + create_access_token(
        {"sub": "tester", "username": "tester", "role": "user"})}


def test_mergeReviewQueueReadAndResolve():
    from neurova.api.endpoints import sleep as sleep_api

    app = FastAPI()
    app.include_router(sleep_api.router, prefix="/api/v1/sleep")
    client = TestClient(app)
    consolidation = SleepConsolidation(memory_manager=None, storage=None)
    consolidation._merge_review_queue = [{
        "review_id": "review-1", "merge_id": "merged-1", "status": "pending",
        "agent_id": "default", "neuser_id": "tester", "user_id": "tester",
        "chat_scope": "direct", "timestamp": 1.0, "source_total": 2,
        "merge_stats": {"temperatureVar": 900.0},
    }]
    agent = SimpleNamespace(
        sleep_consolidation=consolidation,
        config=SimpleNamespace(owner_user_id="tester"),
    )

    with patch.object(sleep_api, "_get_agent", return_value=agent):
        listed = client.get(
            "/api/v1/sleep/default/merge-reviews", headers=_authHeaders())
        resolved = client.post(
            "/api/v1/sleep/default/merge-reviews/review-1/resolve",
            json={"resolution": "accepted"}, headers=_authHeaders())

    assert listed.status_code == 200
    assert [row["review_id"] for row in listed.json()] == ["review-1"]
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"
    assert consolidation.getMergeReviewQueue(status="pending") == []
