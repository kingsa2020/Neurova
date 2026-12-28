# -*- coding: utf-8 -*-
"""C6 批四：sandbox 会话属主隔离 / tasks_api 看板与任务属主。"""

from __future__ import annotations

import os
import time
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("NEUROVA_JWT_SECRET", "test_secret_for_c6_batch4_0123456789abcdef")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_for_c6_batch4_0123456789abcdef")


def _user(uid, role="user", tenant="default"):
    return {"user_id": uid, "username": uid, "role": role, "neuser_id": uid, "tenant_id": tenant}


# ─────────────────────────────────────────────────────────────────────────────
# sandbox
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def sandboxEnv(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.endpoints import sandbox as sandboxApi

    sandboxApi.reset_execution_sandboxes()
    owners = {"mine": "u1", "theirs": "u2"}
    monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: owners.get(aid))
    app = FastAPI()
    app.include_router(sandboxApi.router, prefix="/api/v1/sandbox")
    identity = {"current": _user("u1")}
    app.dependency_overrides[sandboxApi.get_current_user] = lambda: identity["current"]
    client = TestClient(app)
    yield client, identity, sandboxApi
    sandboxApi.reset_execution_sandboxes()


class TestSandboxOwnerIsolation:
    def testForeignUserCannotListReadExecuteCommitOrDestroy(self, sandboxEnv):
        client, identity, sandboxApi = sandboxEnv
        created = client.post("/api/v1/sandbox/start", json={"name": "mine"})
        assert created.status_code == 200, created.text
        sid = created.json()["data"]["id"]

        identity["current"] = _user("u2")
        listed = client.get("/api/v1/sandbox")
        assert listed.status_code == 200
        assert sid not in [s["id"] for s in listed.json()["data"]["sandboxes"]], listed.json()
        assert client.get(f"/api/v1/sandbox/{sid}").status_code == 403
        assert client.post(f"/api/v1/sandbox/{sid}/execute",
                           json={"command": "print(1)"}).status_code == 403
        assert client.post(f"/api/v1/sandbox/{sid}/commit").status_code == 403
        assert client.delete(f"/api/v1/sandbox/{sid}").status_code == 403

        identity["current"] = _user("u1")
        assert client.get(f"/api/v1/sandbox/{sid}").status_code == 200
        assert sid in [s["id"] for s in client.get("/api/v1/sandbox").json()["data"]["sandboxes"]]
        assert client.post(f"/api/v1/sandbox/{sid}/commit").status_code == 200
        assert client.delete(f"/api/v1/sandbox/{sid}").status_code == 200

        identity["current"] = _user("admin", "admin")
        assert client.get(f"/api/v1/sandbox/{sid}").status_code == 404

    def testThoughtSandboxPerUserAndAgentOwnerGate(self, sandboxEnv):
        client, identity, _ = sandboxEnv
        r1 = client.post("/api/v1/sandbox/start", json={"agent_id": "mine", "topic": "t1"})
        assert r1.status_code == 200, r1.text
        assert r1.json()["data"]["id"] == "null"

        identity["current"] = _user("u2")
        r2 = client.post("/api/v1/sandbox/start", json={"agent_id": "theirs", "topic": "t2"})
        assert r2.status_code == 200, r2.text
        assert client.get("/api/v1/sandbox/null").json()["data"]["topic"] == "t2"
        step = client.post("/api/v1/sandbox/null/step", json={"input": "u2-step"})
        assert step.status_code == 200, step.text

        hijack = client.post("/api/v1/sandbox/start", json={"agent_id": "mine", "topic": "evil"})
        assert hijack.status_code == 403, hijack.text

        identity["current"] = _user("u1")
        own = client.get("/api/v1/sandbox/null")
        assert own.status_code == 200 and own.json()["data"]["topic"] == "t1", own.text
        assert client.get("/api/v1/sandbox/null").json()["data"]["topic"] != "t2"

    def testCommitCannotWriteForeignAgentMemory(self, sandboxEnv):
        client, identity, _ = sandboxEnv
        sid = client.post("/api/v1/sandbox/start", json={"name": "mine"}).json()["data"]["id"]
        # u1 不是默认 Agent（无主）的属主，写记忆必须被拒且不改变会话状态
        r = client.post(f"/api/v1/sandbox/{sid}/commit", json={
            "conclusion": "注入他人记忆", "save_to_memory": True,
        })
        assert r.status_code == 403, r.text
        assert client.get(f"/api/v1/sandbox/{sid}").json()["data"]["status"] == "running"
        # 显式不写记忆则正常提交
        ok = client.post(f"/api/v1/sandbox/{sid}/commit", json={
            "conclusion": "仅冻结", "save_to_memory": False,
        })
        assert ok.status_code == 200, ok.text

    def testAdminSeesAllSessions(self, sandboxEnv):
        client, identity, _ = sandboxEnv
        sid = client.post("/api/v1/sandbox/start", json={"name": "u1-code"}).json()["data"]["id"]
        identity["current"] = _user("u2")
        sid2 = client.post("/api/v1/sandbox/start", json={"name": "u2-code"}).json()["data"]["id"]
        identity["current"] = _user("admin", "admin")
        listed = client.get("/api/v1/sandbox").json()["data"]["sandboxes"]
        ids = {s["id"] for s in listed}
        assert {sid, sid2}.issubset(ids), ids


# ─────────────────────────────────────────────────────────────────────────────
# tasks_api
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def tasksEnv(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.endpoints import tasks_api

    monkeypatch.setenv("NEUROVA_TASKS_PATH", str(tmp_path / "tasks_api.json"))
    tasks_api._reboot_load()
    app = FastAPI()
    app.include_router(tasks_api.router, prefix="/api/v1/tasks")
    identity = {"current": _user("u1")}
    app.dependency_overrides[tasks_api.get_current_user] = lambda: identity["current"]
    client = TestClient(app)
    yield client, identity, tasks_api
    tasks_api._boards_store.clear()
    tasks_api._tasks_store.clear()


class TestTasksOwnerIsolation:
    def testBoardAndTaskScopedToOwner(self, tasksEnv):
        client, identity, tasksApi = tasksEnv
        created = client.post("/api/v1/tasks/boards", json={"name": "u1-board"})
        assert created.status_code == 200, created.text
        bid = created.json()["id"]
        assert tasksApi._boards_store[bid]["owner_user_id"] == "u1"

        identity["current"] = _user("u2")
        assert client.get("/api/v1/tasks/boards").json() == []
        assert client.get(f"/api/v1/tasks/boards/{bid}").status_code == 403
        assert client.get(f"/api/v1/tasks/boards/{bid}/tasks").status_code == 403
        assert client.post(f"/api/v1/tasks/boards/{bid}/tasks",
                           json={"title": "hijack"}).status_code == 403
        assert client.get(f"/api/v1/tasks/boards/{bid}/stats").status_code == 403
        assert bid not in tasksApi._boards_store or "hijack" not in str(tasksApi._tasks_store)

        identity["current"] = _user("u1")
        taskResp = client.post(f"/api/v1/tasks/boards/{bid}/tasks", json={"title": "my-task"})
        assert taskResp.status_code == 200, taskResp.text
        tid = taskResp.json()["id"]
        assert tasksApi._tasks_store[tid]["owner_user_id"] == "u1"

        identity["current"] = _user("u2")
        assert client.put(f"/api/v1/tasks/tasks/{tid}", json={"title": "hijack"}).status_code == 403
        assert client.put(f"/api/v1/tasks/tasks/{tid}/move", json={"status": "done"}).status_code == 403

        identity["current"] = _user("u1")
        assert client.put(f"/api/v1/tasks/tasks/{tid}", json={"title": "renamed"}).status_code == 200
        moved = client.put(f"/api/v1/tasks/tasks/{tid}/move", json={"status": "done"})
        assert moved.status_code == 200 and moved.json()["status"] == "done"
        stats = client.get(f"/api/v1/tasks/boards/{bid}/stats")
        assert stats.status_code == 200 and stats.json()["total_tasks"] == 1

        identity["current"] = _user("admin", "admin")
        boards = client.get("/api/v1/tasks/boards").json()
        assert [b["id"] for b in boards] == [bid]
        assert client.get(f"/api/v1/tasks/boards/{bid}/tasks").json()[0]["title"] == "renamed"

    def testDeleteTaskScopedToOwnerAndPersists(self, tasksEnv):
        client, identity, tasksApi = tasksEnv
        bid = client.post("/api/v1/tasks/boards", json={"name": "u1-board"}).json()["id"]
        tid = client.post(
            f"/api/v1/tasks/boards/{bid}/tasks", json={"title": "to-delete"}
        ).json()["id"]

        # 非属主删除被拒且不落地
        identity["current"] = _user("u2")
        assert client.delete(f"/api/v1/tasks/tasks/{tid}").status_code == 403
        assert tid in tasksApi._tasks_store, "非属主删除不得落地"

        # 属主删除成功并从 store/列表/统计消失，重启后仍不在
        identity["current"] = _user("u1")
        resp = client.delete(f"/api/v1/tasks/tasks/{tid}")
        assert resp.status_code == 200, resp.text
        assert resp.json()["code"] == 0
        assert tid not in tasksApi._tasks_store
        assert client.get(f"/api/v1/tasks/boards/{bid}/tasks").json() == []
        assert client.get(f"/api/v1/tasks/boards/{bid}/stats").json()["total_tasks"] == 0
        tasksApi._reboot_load()
        assert tid not in tasksApi._tasks_store
        assert client.get(f"/api/v1/tasks/boards/{bid}/tasks").json() == []

        # 不存在的任务返回 404（原先无路由为 405）
        assert client.delete("/api/v1/tasks/tasks/no-such-task").status_code == 404

        # admin 可删除非本人任务
        tid2 = client.post(
            f"/api/v1/tasks/boards/{bid}/tasks", json={"title": "admin-delete"}
        ).json()["id"]
        identity["current"] = _user("admin", "admin")
        assert client.delete(f"/api/v1/tasks/tasks/{tid2}").status_code == 200
        assert tid2 not in tasksApi._tasks_store

    def testLegacyUnownedBoardOnlyAdmin(self, tasksEnv):
        client, identity, tasksApi = tasksEnv
        tasksApi._boards_store["legacy"] = {
            "id": "legacy", "name": "old", "description": "", "project_id": None,
            "columns": [], "created_at": time.time(), "updated_at": time.time(),
        }
        identity["current"] = _user("u1")
        assert client.get("/api/v1/tasks/boards").json() == []
        assert client.get("/api/v1/tasks/boards/legacy").status_code == 403
        identity["current"] = _user("admin", "admin")
        assert [b["id"] for b in client.get("/api/v1/tasks/boards").json()] == ["legacy"]

    def testVoiceMinutesTaskCarriesOwnerAndIsolatesBoards(self, tasksEnv):
        _, _, tasksApi = tasksEnv
        t1 = tasksApi.createTaskFromVoiceMinutes(
            "u1 task", "d", {"user_id": "u1", "tenant_id": "default", "job_id": "j1"})
        t2 = tasksApi.createTaskFromVoiceMinutes(
            "u2 task", "d", {"user_id": "u2", "tenant_id": "default", "job_id": "j2"})
        assert tasksApi._tasks_store[t1["id"]]["owner_user_id"] == "u1"
        assert tasksApi._tasks_store[t2["id"]]["owner_user_id"] == "u2"
        b1 = tasksApi._boards_store[t1["board_id"]]
        b2 = tasksApi._boards_store[t2["board_id"]]
        assert b1["id"] != b2["id"], "不同用户的语音纪要任务不得落到同一看板"
        assert b1["owner_user_id"] == "u1" and b2["owner_user_id"] == "u2"

        unowned = tasksApi.createTaskFromVoiceMinutes("sys task", "d", {"job_id": "j3"})
        assert tasksApi._tasks_store[unowned["id"]]["owner_user_id"] == ""


class TestVoiceMinutesOwnerPropagation:
    def testPipelineSubmitPassesIdentityIntoSourceMeta(self):
        from neurova.asr import minutes as mins

        created = []

        async def transcribe(audio, language="zh"):
            return {"text": "明天十点开会"}

        def llm(prompt):
            return '{"summary":"开会","kind":"task","task_title":"开会","task_description":"d"}'

        def createTask(title, description, sourceMeta):
            created.append(dict(sourceMeta or {}))
            return {"id": "t1"}

        pipe = mins.RecordingMinutesPipeline(transcribe, llm, createTask)
        r = pipe.submit(b"\x00\x00" * 1600, filename="rec.wav", user_id="u1", tenant_id="tenantA")
        assert r["queued"] is True, r
        deadline = time.time() + 5
        while time.time() < deadline:
            job = pipe.jobStatus(r["job_id"])
            if job and job["status"] in (mins.JOB_DONE, mins.JOB_FAILED):
                break
            time.sleep(0.02)
        assert job["status"] == mins.JOB_DONE, job
        assert created and created[0].get("user_id") == "u1", created
        assert created[0].get("tenant_id") == "tenantA", created
