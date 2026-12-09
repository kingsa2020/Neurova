# -*- coding: utf-8 -*-
"""RAG 评估端点冒烟（P1 #5）：CRUD/evaluate 真跑、generate 无 LLM 503 诚实。"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as auth_mod
from neurova.api.endpoints import benchmark as bm
from neurova.benchmark import rag_eval


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_RAG_EVAL_DATASETS", str(tmp_path / "ds.json"))
    rag_eval._datasets_path.cache_clear() if hasattr(rag_eval._datasets_path, "cache_clear") else None
    app = FastAPI()
    app.include_router(bm.router, prefix="/api/v1/benchmark")
    app.dependency_overrides[auth_mod.get_current_user] = lambda: {"user_id": "u1", "role": "user"}
    return TestClient(app)


def _mk_dataset(client):
    return client.post(
        "/api/v1/benchmark/rag-datasets",
        json={
            "name": "smoke", "description": "",
            "items": [
                {"query": "q1", "gold_chunk_ids": ["kA#0"], "gold_answer": None},
                {"query": "q2", "gold_chunk_ids": ["kZ#0"], "gold_answer": None},
            ],
        },
    ).json()["data"]


def test_dataset_crud_endpoints(client):
    ds = _mk_dataset(client)
    assert client.get("/api/v1/benchmark/rag-datasets").json()["data"]["datasets"][0]["id"] == ds["id"]
    upd = client.put(
        f"/api/v1/benchmark/rag-datasets/{ds['id']}",
        json={"name": "renamed", "description": "", "items": []},
    )
    assert upd.json()["data"]["name"] == "renamed"
    assert client.delete(f"/api/v1/benchmark/rag-datasets/{ds['id']}").status_code == 200
    assert client.delete(f"/api/v1/benchmark/rag-datasets/{ds['id']}").status_code == 404


def test_evaluate_endpoint_real_metrics(client, monkeypatch):
    ds = _mk_dataset(client)

    class _Repo:
        def search_visible_items(self, user, query, agent_id=None, limit=20, **kw):
            table = {"q1": [("kA", [0, 1])], "q2": [("kX", [0])]}
            out = []
            for kid, idxs in table.get(query, []):
                out.append({
                    "knowledge_id": kid, "score": 1.0,
                    "chunk_hits": [{"chunk_index": i, "score": 1.0 - j * 0.1} for j, i in enumerate(idxs)],
                })
            return out

    import neurova.knowledge.repository as repo_mod

    monkeypatch.setattr(repo_mod, "get_knowledge_repository", lambda: _Repo())
    r = client.post("/api/v1/benchmark/rag-evaluate", json={"dataset_id": ds["id"], "top_k": 3})
    data = r.json()["data"]
    assert data["n_items"] == 2
    # q1 recall@1=1（kA#0 首位）、q2 全错 → 均值 0.5
    assert data["mean"]["recall@1"] == pytest.approx(0.5)


def test_generate_without_llm_is_503_honest(client, monkeypatch):
    monkeypatch.setattr(bm, "_rag_llm_fn", lambda agent_id: None)
    r = client.post("/api/v1/benchmark/rag-datasets/generate", json={"sample_n": 3})
    assert r.status_code == 503
    assert "拒绝伪造" in r.json()["detail"]


def test_generate_endpoint_with_fake_llm(client, monkeypatch):
    monkeypatch.setattr(bm, "_rag_llm_fn", lambda agent_id: (lambda prompt: '{"question": "这讲什么？", "answer": "讲块内容"}'))

    class _Repo:
        def visible_items(self, user, scope="all", agent_id=None, **kw):
            return [{
                "knowledge_id": "kA", "title": "T", "content": "甲乙丙",
                "chunks": [{"char_start": i, "char_end": i + 1} for i in range(3)],
            }]

    import neurova.knowledge.repository as repo_mod

    monkeypatch.setattr(repo_mod, "get_knowledge_repository", lambda: _Repo())
    r = client.post("/api/v1/benchmark/rag-datasets/generate", json={"sample_n": 2})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["generated"] == 2
    assert all("#" in c for row in data["dataset"]["items"] for c in row["gold_chunk_ids"])


def test_generate_cross_entry_without_llm_uses_template(client, monkeypatch):
    """cross_entry 模板路径不依赖 LLM；无模型时也应出题，而不是 503。"""
    monkeypatch.setattr(bm, "_rag_llm_fn", lambda agent_id: None)

    class _Repo:
        def visible_items(self, user, scope="all", agent_id=None, **kw):
            return [
                {"knowledge_id": "k1", "title": "台账", "chunks": [
                    {"content": "项目甲 的 负责人 是 张三"},
                    {"content": "项目甲 的 预算 是 50 万"},
                ]},
                {"knowledge_id": "k2", "title": "台账", "chunks": [
                    {"content": "项目乙 的 负责人 是 李四"},
                    {"content": "项目乙 的 预算 是 80 万"},
                ]},
                {"knowledge_id": "k3", "title": "人事", "chunks": [
                    {"content": "张三 的 城市 是 上海"},
                    {"content": "张三 的 职位 是 架构师"},
                ]},
            ]

    import neurova.knowledge.repository as repo_mod
    monkeypatch.setattr(repo_mod, "get_knowledge_repository", lambda: _Repo())

    r = client.post(
        "/api/v1/benchmark/rag-datasets/generate",
        json={"sample_n": 3, "mode": "cross_entry"},
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["mode"] == "cross_entry"
    assert data["generated"] >= 1
    for row in data["dataset"]["items"]:
        assert len(row["support_chunk_ids"]) >= 2
        assert len(row["decoy_chunk_ids"]) >= 2
        assert row["category"] == "multi_hop"


def test_generate_cross_entry_save_as_dataset_is_422(client, monkeypatch):
    """cross_entry schema 与 RAG eval 数据集不同，保存必须诚实拒绝。"""
    monkeypatch.setattr(bm, "_rag_llm_fn", lambda agent_id: None)
    r = client.post(
        "/api/v1/benchmark/rag-datasets/generate",
        json={"sample_n": 2, "mode": "cross_entry", "save_as_dataset": True},
    )
    assert r.status_code == 422
    assert "cross_entry" in r.json()["detail"]


def test_generate_unknown_mode_is_422(client, monkeypatch):
    monkeypatch.setattr(bm, "_rag_llm_fn", lambda agent_id: None)
    r = client.post(
        "/api/v1/benchmark/rag-datasets/generate",
        json={"sample_n": 2, "mode": "bogus"},
    )
    assert r.status_code == 422
