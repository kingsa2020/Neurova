# -*- coding: utf-8 -*-
"""F-37：synonym_api 写面 admin 门、JSON 持久化与导出路径相对数据根解析。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints import synonym_api


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    synonym_api._loadedPath = None
    synonym_api._synonyms_store.clear()
    yield tmp_path
    synonym_api._loadedPath = None
    synonym_api._synonyms_store.clear()


def _client(role="user"):
    app = FastAPI()
    app.include_router(synonym_api.router, prefix="/synonyms")
    app.dependency_overrides[synonym_api.get_current_user] = lambda: {
        "user_id": "u-syn", "username": "syn", "role": role}
    return TestClient(app)


def testWriteEndpointsRequireAdmin(env):
    userClient = _client("user")
    r1 = userClient.post("/synonyms", json={"word": "ai", "synonyms": ["人工智能"]})
    r2 = userClient.put("/synonyms/config/llm", json={"enabled": True, "max_expansions": 9})
    r3 = userClient.post("/synonyms/save", params={"file_path": "x.json"})
    assert (r1.status_code, r2.status_code, r3.status_code) == (403, 403, 403)
    # 读面仍允许登录用户
    assert userClient.get("/synonyms").status_code == 200


def testSynonymsAndConfigPersistAcrossReload(env):
    admin = _client("admin")
    r = admin.post("/synonyms", json={"word": "AI", "synonyms": ["人工智能"], "category": "tech"})
    assert r.status_code == 200, r.text
    r = admin.put("/synonyms/config/llm", json={"enabled": False, "max_expansions": 9, "boost_exact": False})
    assert r.status_code == 200, r.text

    # 模拟进程重启：丢弃内存与已加载标记，重新从数据根 JSON 读
    synonym_api._loadedPath = None
    synonym_api._synonyms_store.clear()
    synonym_api._config.update({"enabled": True, "max_expansions": 5, "boost_exact": True})

    got = admin.get("/synonyms/ai")
    assert got.status_code == 200, f"重启后同义词丢失: {got.text}"
    assert got.json()["synonyms"] == ["人工智能"]
    cfg = admin.get("/synonyms/config/llm").json()["data"]
    assert cfg["enabled"] is False and cfg["max_expansions"] == 9
    assert (env / "data" / "synonyms.json").exists()


def testRelativeExportPathResolvesUnderDataRoot(env):
    admin = _client("admin")
    admin.post("/synonyms", json={"word": "cloud", "synonyms": ["云"]})
    resp = admin.post("/synonyms/save", params={"file_path": "relative/export.json"})
    assert resp.status_code == 200, resp.text
    base = synonym_api._exportBase()
    assert (base / "relative" / "export.json").exists(), "相对路径未锚定数据根导出目录"

    synonym_api._loadedPath = None
    synonym_api._synonyms_store.clear()
    loaded = admin.post("/synonyms/load", params={"file_path": "relative/export.json"})
    assert loaded.status_code == 200, loaded.text
    assert admin.get("/synonyms/cloud").status_code == 200
