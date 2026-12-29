# -*- coding: utf-8 -*-
"""BackupOrchestrator admin API 接线测试（防孤儿代码回归）。

BackupOrchestrator（Ed25519 签名备份，commit 3923ce3）能力完整但此前
无 API/CLI 触达——本测试锁定 /v1/backups 三端点的接线与信任语义。
"""
import json
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.auth_headers import overrideIdentity


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # 隔离：key 与备份产物落 tmp；sources 指向 tmp 目录
    monkeypatch.setenv("NEUROVA_BACKUP_KEY_PATH", str(tmp_path / "key.bin"))
    monkeypatch.setenv("NEUROVA_BACKUP_WORK_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv(
        "NEUROVA_BACKUP_SOURCES",
        json.dumps({"sessions": str(tmp_path / "sessions"), "agent_workspaces": str(tmp_path / "ws")}),
    )

    from neurova.api.endpoints import backup_api

    backup_api._reset_backup_orchestrator()
    app = FastAPI()
    app.include_router(backup_api.router, prefix="/v1/backups")
    yield TestClient(app)
    backup_api._reset_backup_orchestrator()


@pytest.fixture()
def authed_client(client):
    from neurova.api.deps import get_current_user

    def fake_admin():
        return {"username": "admin", "role": "admin"}

    overrideIdentity(client.app, fake_admin)
    yield client
    client.app.dependency_overrides.clear()


def _make_source(tmp_path: Path):
    (tmp_path / "sessions").mkdir(exist_ok=True)
    (tmp_path / "sessions" / "a.json").write_text('{"k": 1}', encoding="utf-8")
    (tmp_path / "ws").mkdir(exist_ok=True)
    (tmp_path / "ws" / "cfg.json").write_text('{"w": 2}', encoding="utf-8")


def test_create_backup_returns_signed_zip(authed_client, tmp_path):
    _make_source(tmp_path)
    resp = authed_client.post("/v1/backups/create")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    zip_path = Path(body["data"]["zip_path"])
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert "sessions/a.json" in names
        assert "agent_workspaces/cfg.json" in names
        assert "meta.json" in names


def test_list_and_restore_roundtrip(authed_client, tmp_path):
    _make_source(tmp_path)
    created = authed_client.post("/v1/backups/create").json()["data"]["zip_path"]

    listed = authed_client.get("/v1/backups").json()
    assert listed["success"] is True
    assert any(item["zip_path"] == created for item in listed["data"]["items"])

    # 破坏源文件后恢复
    (tmp_path / "sessions" / "a.json").unlink()
    resp = authed_client.post("/v1/backups/restore", json={"zip_path": created})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    assert body["data"]["write_back"]["written"] >= 1
    assert (tmp_path / "sessions" / "a.json").read_text(encoding="utf-8") == '{"k": 1}'


def test_restoreRoundtripPreservesBinaryPayload(authed_client, tmp_path):
    raw = b"\x89PNG\r\n\x1a\n\x00\xff\xfe\x80payload"
    (tmp_path / "sessions").mkdir(exist_ok=True)
    (tmp_path / "ws").mkdir(exist_ok=True)
    (tmp_path / "sessions" / "blob.bin").write_bytes(raw)

    created = authed_client.post("/v1/backups/create")
    assert created.status_code == 200, created.text
    zip_path = created.json()["data"]["zip_path"]
    (tmp_path / "sessions" / "blob.bin").unlink()

    restored = authed_client.post("/v1/backups/restore", json={"zip_path": zip_path})
    assert restored.status_code == 200, restored.text
    assert restored.json()["data"]["write_back"]["written"] >= 1
    assert (tmp_path / "sessions" / "blob.bin").read_bytes() == raw


def test_restoreLegacyWithoutMetaWithTrust(authed_client, tmp_path):
    raw = b"\x00\x01legacy-binary"
    (tmp_path / "sessions").mkdir(exist_ok=True)
    (tmp_path / "ws").mkdir(exist_ok=True)
    legacy = tmp_path / "legacy-no-meta.zip"
    with zipfile.ZipFile(legacy, "w") as zf:
        zf.writestr("sessions/blob.bin", raw)

    rejected = authed_client.post("/v1/backups/restore", json={"zip_path": str(legacy)})
    assert rejected.status_code in (400, 409)

    restored = authed_client.post(
        "/v1/backups/restore", json={"zip_path": str(legacy), "trust": True}
    )
    assert restored.status_code == 200, restored.text
    assert (tmp_path / "sessions" / "blob.bin").read_bytes() == raw


def test_restore_rejects_foreign_signature(authed_client, tmp_path):
    from neurova.backup.trust import SigningKey, sign_backup

    other_key_dir = tmp_path / "other"
    other_key_dir.mkdir()
    foreign_zip = tmp_path / "foreign.zip"
    with zipfile.ZipFile(foreign_zip, "w") as zf:
        zf.writestr("sessions/c.json", "y")
        zf.writestr("meta.json", json.dumps({"scheme": "hmac-sha256-v1", "backup_id": "x"}))
    sign_backup(foreign_zip, SigningKey(other_key_dir / "k.bin"))

    resp = authed_client.post("/v1/backups/restore", json={"zip_path": str(foreign_zip)})
    assert resp.status_code == 409  # TrustRequiredError → 409，绝不静默恢复


def test_restore_rejects_zip_slip(authed_client, tmp_path):
    # 本实例签名的包，但条目路径越界（Zip Slip）——写回应拒绝
    from neurova.backup.trust import sign_backup

    orch_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(orch_zip, "w") as zf:
        zf.writestr("sessions/../../evil.json", "pwned")
        zf.writestr("meta.json", json.dumps({"scheme": "hmac-sha256-v1", "backup_id": "s"}))
    sign_backup(orch_zip, _local_key(tmp_path))

    resp = authed_client.post("/v1/backups/restore", json={"zip_path": str(orch_zip)})
    assert resp.status_code == 200
    body = resp.json()
    assert body["data"]["write_back"]["skipped"] >= 1
    assert not (tmp_path / "evil.json").exists()


def _local_key(tmp_path: Path):
    from neurova.api.endpoints import backup_api

    return backup_api.get_backup_orchestrator().key


def test_unauthenticated_rejected(client):
    assert client.post("/v1/backups/create").status_code in (401, 403)


def test_default_sources_follow_injected_workspace_root(tmp_path, monkeypatch):
    """未给 NEUROVA_BACKUP_SOURCES 时，按 v2 布局逐 agent 备份 <agent_root>。"""
    from neurova.api.endpoints import backup_api

    monkeypatch.delenv("NEUROVA_BACKUP_SOURCES", raising=False)
    monkeypatch.setenv("NEUROVA_AGENT_WORKSPACES_DIR", str(tmp_path / "wsRoot"))
    monkeypatch.setenv("NEUROVA_BACKUP_KEY_PATH", str(tmp_path / "key.bin"))
    monkeypatch.setenv("NEUROVA_BACKUP_WORK_DIR", str(tmp_path / "backups"))
    agent_root = tmp_path / "wsRoot" / "kai"
    agent_root.mkdir(parents=True)
    (agent_root / "agent_config.json").write_text("{}", encoding="utf-8")

    backup_api._reset_backup_orchestrator()
    try:
        # F-40：源清单改由 _resolveBackupSources() 现算（不再挂在 orchestrator 单例上）
        sources = backup_api._resolveBackupSources()
    finally:
        backup_api._reset_backup_orchestrator()

    assert Path(sources["agents/kai"]) == agent_root
    assert Path(sources["agents/kai"]).is_absolute()


# ---------------------------------------------------------------------------
# F-40：备份源按每次请求现算（不随 orchestrator 单例固化）+ 备份/恢复不阻塞事件循环
# ---------------------------------------------------------------------------


def _agentDir(root: Path, agent_id: str, payload: str = "x") -> Path:
    d = root / agent_id
    d.mkdir(parents=True)
    (d / "agent_config.json").write_text("{}", encoding="utf-8")
    (d / "note.txt").write_text(payload, encoding="utf-8")
    return d


def _backupClient(monkeypatch, tmp_path: Path):
    from neurova.api.endpoints import backup_api

    monkeypatch.delenv("NEUROVA_BACKUP_SOURCES", raising=False)
    monkeypatch.setenv("NEUROVA_AGENT_WORKSPACES_DIR", str(tmp_path / "wsRoot"))
    monkeypatch.setenv("NEUROVA_BACKUP_KEY_PATH", str(tmp_path / "key.bin"))
    monkeypatch.setenv("NEUROVA_BACKUP_WORK_DIR", str(tmp_path / "backups"))
    backup_api._reset_backup_orchestrator()
    app = FastAPI()
    app.include_router(backup_api.router, prefix="/v1/backups")
    overrideIdentity(app, {"username": "admin", "role": "admin"})
    return TestClient(app)


def test_newAgentIsIncludedAfterOrchestratorCreated(tmp_path, monkeypatch):
    """单例先于新 Agent 建立，后续 create_backup 仍要纳入新 Agent（旧实现固化 sources）。"""
    from neurova.api.endpoints import backup_api

    wsRoot = tmp_path / "wsRoot"
    _agentDir(wsRoot, "alpha", "a")
    client = _backupClient(monkeypatch, tmp_path)
    try:
        # 旧实现：此刻单例创建时 snapshot 源清单（只有 alpha）
        backup_api.get_backup_orchestrator()
        _agentDir(wsRoot, "beta", "b")

        resp = client.post("/v1/backups/create")
        assert resp.status_code == 200, resp.text
        zip_path = Path(resp.json()["data"]["zip_path"])
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
        assert "agents/alpha/note.txt" in names
        assert "agents/beta/note.txt" in names, "新建 Agent 未被纳入备份（备份源仍固化在单例创建时）"
    finally:
        backup_api._reset_backup_orchestrator()


def test_restoreWritesBackToAgentCreatedAfterOrchestrator(tmp_path, monkeypatch):
    """restore 回写前缀表也要现算：单例建立后新建的 Agent 目录仍能写回。"""
    from neurova.api.endpoints import backup_api

    wsRoot = tmp_path / "wsRoot"
    _agentDir(wsRoot, "alpha", "a")
    client = _backupClient(monkeypatch, tmp_path)
    try:
        orch = backup_api.get_backup_orchestrator()
        beta = _agentDir(wsRoot, "beta", "b-data")
        zip_path = orch.create_backup({"agents/beta": beta})
        (beta / "note.txt").unlink()

        resp = client.post("/v1/backups/restore", json={"zip_path": str(zip_path)})
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["write_back"]["written"] == 2, "新建 Agent 恢复被当作未知前缀跳过"
        assert (beta / "note.txt").read_text(encoding="utf-8") == "b-data"
    finally:
        backup_api._reset_backup_orchestrator()


def test_createBackupOffloadsWorkFromEventLoop(monkeypatch):
    """create_backup 打包必须走线程池（asyncio.to_thread），不在事件循环线程阻塞。"""
    import asyncio
    import threading

    from neurova.api.endpoints import backup_api

    monkeypatch.setenv("NEUROVA_BACKUP_SOURCES", "{}")
    seen = {}
    loop_thread = threading.get_ident()

    def slowCreate(sources):
        seen["thread"] = threading.get_ident()
        return Path("fake-backup.zip")

    fakeOrch = type("_Orch", (), {"create_backup": staticmethod(slowCreate), "default_sources": {}})()
    monkeypatch.setattr(backup_api, "get_backup_orchestrator", lambda: fakeOrch)

    result = asyncio.run(backup_api.create_backup(admin={"username": "admin"}))
    assert result["success"] is True
    assert seen.get("thread") != loop_thread, "create_backup 仍在事件循环线程同步阻塞"


def test_restoreBackupOffloadsWorkFromEventLoop(monkeypatch):
    """restore 解包 + 写回同样走线程池，不在事件循环线程阻塞。"""
    import asyncio
    import threading

    from neurova.api.endpoints import backup_api

    seen = {}
    loop_thread = threading.get_ident()

    def slowRestore(zip_path, apply_fn, trust=False):
        seen["thread"] = threading.get_ident()
        return {"mode": "trusted", "files": {}}

    fakeOrch = type("_Orch", (), {"restore_backup": staticmethod(slowRestore)})()
    monkeypatch.setattr(backup_api, "get_backup_orchestrator", lambda: fakeOrch)

    result = asyncio.run(backup_api.restore_backup(backup_api.RestoreRequest(zip_path="x.zip")))
    assert result["success"] is True
    assert seen.get("thread") != loop_thread, "restore_backup 仍在事件循环线程同步阻塞"
