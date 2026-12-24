# -*- coding: utf-8 -*-
"""媒体资产 ↔ 记忆 回指契约（单源关系表 + 三写入面 + 双读面）。

五处既有缺口：
1. 关系没有事实源：`Attachment` 死模型 / `media_index.json.memory_id` 无人写 /
   `artifacts` 无记忆关联；
2. 对话回合带附件落记忆后不留任何媒体引用；
3. `/media/memory/{memory_id}` 依赖从未写入的索引字段；
4. 旧 `memory_attachments` 迁移到 artifacts 时丢掉 `memory_ids`；
5. 删除媒体/文件后无关联清理，且资产侧读不到记忆回指。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def link_data_dir(tmp_path, monkeypatch):
    """把 users.db（关系表默认落点）与记忆/文件元数据都收到 tmp。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(data_dir))
    from neurova.core.database import close_all_pools

    yield data_dir
    close_all_pools()


def testLinkRegistryIsBidirectionalScopedAndValidated(tmp_path):
    from neurova.core import memory_media_links as links

    db = str(tmp_path / "users.db")
    assert links.linkMemoryAsset(
        "m-1", "file", "f-1", agent_id="ag1", user_id="u1", db_path=db
    ) is True
    # 幂等：同关系重复链接不新增
    assert links.linkMemoryAsset(
        "m-1", "file", "f-1", agent_id="ag1", user_id="u1", db_path=db
    ) is False
    assert links.listMemoryAssetRefs("m-1", agent_id="ag1", db_path=db) == [
        {"kind": "file", "asset_id": "f-1"}
    ]
    assert links.listMemoryIdsForAsset("file", "f-1", db_path=db) == ["m-1"]
    assert links.listMemoryAssetRefs("m-1", agent_id="ag2", db_path=db) == []
    assert links.unlinkAsset("file", "f-1", db_path=db) == 1
    assert links.listMemoryIdsForAsset("file", "f-1", db_path=db) == []
    with pytest.raises(ValueError):
        links.linkMemoryAsset("m-1", "unknown", "x", db_path=db)
    with pytest.raises(ValueError):
        links.linkMemoryAsset("", "file", "x", db_path=db)


def testSaveMemoryLinksThisTurnAttachmentsToBothTurnMemories(link_data_dir):
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager
    from neurova.core import memory_media_links as links
    from neurova.post_chat_pipeline import PostChatPipeline

    manager = MemoryManager(
        db_path=str(link_data_dir / "mem.db"),
        agent_id="ag1",
        neuser_id="nu1",
        user_id="u1",
        enable_buffer=False,
    )
    pipeline = PostChatPipeline.__new__(PostChatPipeline)
    pipeline._get_dependency = lambda name: manager if name == "memory_manager" else None
    token = PostChatPipeline._step_results_ctx.set([])
    try:
        metadata = {
            "user_id": "u1",
            "attachments": [
                {"file_id": "f-1", "filename": "a.png", "file_type": "image"},
                {"file_id": "f-2", "filename": "b.wav", "file_type": "audio"},
                {"filename": "no-file-id.png"},
            ],
        }
        asyncio.run(
            pipeline._step_save_memory("看这两张图", "收到", "s1", True, metadata)
        )
        rows = manager.get_all_memories()
        by_role = {
            row["metadata"].get("sender_type"): row for row in rows if row.get("metadata")
        }
        assert {"user", "agent"} <= set(by_role), rows
        for role in ("user", "agent"):
            refs = links.listMemoryAssetRefs(
                by_role[role]["id"], agent_id="ag1"
            )
            assert refs == [
                {"kind": "file", "asset_id": "f-1"},
                {"kind": "file", "asset_id": "f-2"},
            ], (role, refs)

        # 无附件的普通回合不写关系
        asyncio.run(pipeline._step_save_memory("普通问题", "普通回答", "s2", True, None))
        plain = next(
            row for row in manager.get_all_memories()
            if row["content"] == "用户: 普通问题"
        )
        assert links.listMemoryAssetRefs(plain["id"], agent_id="ag1") == []
    finally:
        PostChatPipeline._step_results_ctx.reset(token)
        manager.close()


def testMemoryApiProjectionCarriesLinkedMedia(link_data_dir):
    from neurova.api.endpoints.memory.base import memory_to_dict
    from neurova.cognitive_layers.memory_layer.models import Memory
    from neurova.core import memory_media_links as links

    links.linkMemoryAsset("m-1", "file", "f-1", agent_id="ag1", user_id="u1")
    links.linkMemoryAsset("m-1", "media", "media-1", agent_id="ag1", user_id="u1")
    links.linkMemoryAsset("m-2", "artifact", "art-1", agent_id="ag1", user_id="u1")

    dict_projection = memory_to_dict(
        {"id": "m-1", "agent_id": "ag1", "content": "看图", "metadata": {}}, owned=True
    )
    assert dict_projection["media"] == [
        {"kind": "file", "asset_id": "f-1"},
        {"kind": "media", "asset_id": "media-1"},
    ]
    object_projection = memory_to_dict(
        Memory(id="m-2", content="产物", agent_id="ag1"), owned=True
    )
    assert object_projection["media"] == [
        {"kind": "artifact", "asset_id": "art-1"}
    ]


def _media_client(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.auth import get_current_user
    from neurova.api.endpoints import media as media_module

    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir(exist_ok=True)
    monkeypatch.setattr(media_module, "_INDEX_FILE", str(tmp_path / "media_index.json"))
    monkeypatch.setattr(media_module, "_CONFIG_FILE", str(tmp_path / "media_config.json"))
    monkeypatch.setattr(media_module, "_media_store", {})
    monkeypatch.setitem(
        media_module._media_config, "storage_path", str(tmp_path / "media_storage")
    )
    app = FastAPI()
    app.include_router(media_module.router, prefix="/api/v1/media")
    caller = {"user_id": "u1", "username": "u1", "role": "admin"}
    app.dependency_overrides[get_current_user] = lambda: dict(caller)
    client = TestClient(app, raise_server_exceptions=False)
    client.store = media_module._media_store
    return client, media_module


def testMediaSaveWithMemoryIdWritesCanonicalLinkAndDeleteCleans(tmp_path, monkeypatch):
    from neurova.core import memory_media_links as links

    client, media_module = _media_client(tmp_path, monkeypatch)
    try:
        resp = client.post(
            "/api/v1/media/save",
            files={"file": ("pic.png", io.BytesIO(b"png-bytes"), "image/png")},
            data={"media_type": "image", "agent_id": "ag1", "memory_id": "m-1"},
        )
        assert resp.status_code == 200, resp.text
        media_id = resp.json()["data"]["media_id"]
        assert resp.json()["data"]["memory_id"] == "m-1"
        assert links.listMemoryAssetRefs("m-1", agent_id="ag1") == [
            {"kind": "media", "asset_id": media_id}
        ]
        # 重启（清内存 + 重读索引）后读面仍给出记忆回指
        media_module._media_store.clear()
        media_module._load_index()
        listed = client.get(
            "/api/v1/media/list", params={"agent_id": "ag1"}
        ).json()["data"]["media"]
        assert listed[0]["memory_id"] == "m-1"
        assert listed[0]["memory_ids"] == ["m-1"]
        memory_media = client.get("/api/v1/media/memory/m-1").json()["data"]
        assert [m["media_id"] for m in memory_media["media"]] == [media_id]
        metadata = client.get(f"/api/v1/media/{media_id}/metadata").json()["data"]
        assert metadata["memory_ids"] == ["m-1"]
        # 彻底删除后关系清理（不留指向已删资产的悬空行）
        assert client.delete(f"/api/v1/media/{media_id}").status_code == 200
        assert links.listMemoryAssetRefs("m-1", agent_id="ag1") == []
    finally:
        media_module._media_store.clear()


def testMediaMemoryEndpointKeepsLegacyIndexMemoryIdReadable(tmp_path, monkeypatch):
    client, media_module = _media_client(tmp_path, monkeypatch)
    try:
        client.store["media-legacy"] = {
            "media_id": "media-legacy",
            "filename": "old.png",
            "media_type": "image",
            "mime_type": "image/png",
            "size": 3,
            "agent_id": "ag1",
            "user_id": "u1",
            "memory_id": "legacy-m",
            "storage_path": str(tmp_path / "old.png"),
            "created_at": 1.0,
            "is_deleted": False,
        }
        body = client.get("/api/v1/media/memory/legacy-m").json()["data"]
        assert [m["media_id"] for m in body["media"]] == ["media-legacy"]
        assert body["media"][0]["memory_id"] == "legacy-m"
    finally:
        media_module._media_store.clear()


def testFilesApiExposesMemoryIdsAndDeleteCleansLinks(tmp_path, monkeypatch, link_data_dir):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.auth import get_current_user
    from neurova.api.endpoints import files_api
    from neurova.core import memory_media_links as links

    monkeypatch.setattr(files_api, "STORAGE_ROOT", tmp_path / "storage/users")
    monkeypatch.setattr(files_api, "_FILES_DB_PATH", str(link_data_dir / "users.db"))
    monkeypatch.setattr(files_api, "_files_store", {})
    info = files_api.persistBytes(
        user_id="u1",
        agent_id="ag1",
        session_id="s1",
        filename="photo.png",
        data=b"png-bytes",
        dbPath=str(link_data_dir / "users.db"),
    )
    links.linkMemoryAsset(
        "m-1", "file", info["file_id"], agent_id="ag1", user_id="u1"
    )

    app = FastAPI()
    app.include_router(files_api.router, prefix="/v1/files")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "u1", "username": "u1", "role": "user"
    }
    client = TestClient(app, raise_server_exceptions=False)
    detail = client.get(f"/v1/files/{info['file_id']}").json()
    assert detail["memory_ids"] == ["m-1"]
    assert client.delete(f"/v1/files/{info['file_id']}").status_code == 200
    assert links.listMemoryAssetRefs("m-1", agent_id="ag1") == []


def testArtifactRegistryCarriesMemoryIdsAndDeleteExposure(tmp_path, monkeypatch, link_data_dir):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.auth import get_current_user
    from neurova.api.endpoints import artifacts_api
    from neurova.core import memory_media_links as links
    from neurova.core.agent_workspaces import get_agent_root, get_agent_workspace_dir

    workspaces = tmp_path / "workspaces"
    monkeypatch.setenv("NEUROVA_AGENT_WORKSPACES_DIR", str(workspaces))
    reg = get_agent_root() / "agents" / "agents.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(json.dumps({"ag1": {"name": "ag1"}}), encoding="utf-8")
    ws = get_agent_workspace_dir("ag1")
    ws.mkdir(parents=True, exist_ok=True)
    path = ws / "report.png"
    path.write_bytes(b"png")
    artifacts_api._artifacts_store.clear()
    try:
        info = artifacts_api.register_artifact(
            str(path),
            agent_id="ag1",
            user_id="u1",
            memory_ids=["m-1", "m-2"],
            db_path=str(link_data_dir / "users.db"),
        )
        assert links.listMemoryAssetRefs("m-1", agent_id="ag1") == [
            {"kind": "artifact", "asset_id": info["artifact_id"]}
        ]
        assert links.listMemoryIdsForAsset("artifact", info["artifact_id"]) == [
            "m-1", "m-2"
        ]
        # 幂等复用已有 artifact 时补挂新记忆
        artifacts_api.register_artifact(
            str(path),
            agent_id="ag1",
            user_id="u1",
            memory_ids=["m-3"],
            db_path=str(link_data_dir / "users.db"),
        )
        assert "m-3" in links.listMemoryIdsForAsset("artifact", info["artifact_id"])

        app = FastAPI()
        app.include_router(artifacts_api.router, prefix="/v1/artifacts")
        app.dependency_overrides[get_current_user] = lambda: {
            "user_id": "u1", "username": "u1", "role": "user"
        }
        client = TestClient(app, raise_server_exceptions=False)
        meta = client.get(f"/v1/artifacts/{info['artifact_id']}").json()
        assert set(meta["memory_ids"]) == {"m-1", "m-2", "m-3"}
    finally:
        artifacts_api._artifacts_store.clear()


@pytest.mark.timeout(90)
def testLegacyMemoryAttachmentMigrationPreservesMemoryIds(tmp_path, monkeypatch):
    """旧 memory_attachments -> artifacts 迁移必须保下 memory_ids 关系，不再丢。"""
    from neurova.core.database import close_all_pools

    agent_root = tmp_path / "agents"
    workspace = agent_root / "ag1" / "workspaces"
    attach_dir = workspace / "attachments"
    attach_dir.mkdir(parents=True)
    target_file = attach_dir / "legacy.txt"
    content = b"legacy data"
    target_file.write_bytes(content)
    source_db = tmp_path / "memory.db"
    target_db = tmp_path / "users.db"
    conn = sqlite3.connect(source_db)
    try:
        conn.executescript(
            """
            CREATE TABLE attachments (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, stored_name TEXT NOT NULL,
                file_path TEXT NOT NULL, file_size INTEGER NOT NULL, file_type TEXT,
                mime_type TEXT, file_category TEXT, file_hash TEXT, metadata TEXT,
                created_at TEXT NOT NULL, updated_at TEXT, agent_id TEXT, user_id TEXT
            );
            CREATE TABLE memory_attachments (
                memory_id TEXT NOT NULL, attachment_id TEXT NOT NULL,
                created_at TEXT NOT NULL, PRIMARY KEY (memory_id, attachment_id)
            );
            """
        )
        conn.execute(
            "INSERT INTO attachments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "att-1", "legacy.txt", "legacy.txt", str(target_file),
                len(content), ".txt", "text/plain", "document",
                hashlib.md5(content).hexdigest(), "{}",
                "2026-01-01T00:00:00+00:00", None, "ag1", "u1",
            ),
        )
        conn.execute(
            "INSERT INTO memory_attachments VALUES (?,?,?)",
            ("m-1", "att-1", "2026-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO memory_attachments VALUES (?,?,?)",
            ("m-2", "att-1", "2026-01-01T00:00:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()

    migrator = Path(__file__).resolve().parents[3] / "scripts" / "migrate_memory_attachments_to_artifacts.py"
    env = os.environ.copy()
    env["NEUROVA_AGENT_WORKSPACES_DIR"] = str(agent_root)
    env["NEUROVA_DATA_DIR"] = str(tmp_path / "data")
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            str(migrator),
            "--source-db",
            str(source_db),
            "--target-db",
            str(target_db),
            "--agent-id",
            "ag1",
        ],
        cwd=str(Path(__file__).resolve().parents[3]),
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    artifact_id = report["results"][0]["artifact_id"]
    conn = sqlite3.connect(target_db)
    try:
        rows = conn.execute(
            "SELECT memory_id, agent_id, asset_kind, asset_id FROM memory_media_links"
            " ORDER BY memory_id"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [
        ("m-1", "ag1", "artifact", artifact_id),
        ("m-2", "ag1", "artifact", artifact_id),
    ]
    close_all_pools()


def testDeadAttachmentModelIsRetired():
    from neurova.cognitive_layers.memory_layer import models

    assert not hasattr(models, "Attachment"), (
        "Attachment dataclass 是旧附件语义遗留、生产零实例化；关系已收口到"
        " memory_media_links，应删除以免第三份模型漂移"
    )


def testHardForgetCleansMemoryMediaLinks(link_data_dir):
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager
    from neurova.core import memory_media_links as links

    manager = MemoryManager(
        db_path=str(link_data_dir / "forget.db"),
        agent_id="ag1",
        neuser_id="nu1",
        user_id="u1",
        enable_buffer=False,
    )
    try:
        mid = manager.remember("看图记忆", memory_type="episodic", origin="owner")
        links.linkMemoryAsset(mid, "file", "f-1", agent_id="ag1", user_id="u1")
        assert links.listMemoryAssetRefs(mid, agent_id="ag1") == [
            {"kind": "file", "asset_id": "f-1"}
        ]
        assert manager.forget(mid, soft=False) is True
        assert links.listMemoryAssetRefs(mid, agent_id="ag1") == []
    finally:
        manager.close()
