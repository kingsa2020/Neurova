# -*- coding: utf-8 -*-
"""F-44 残留全局/跨用户面回归（审计 2026-12-17 §5.1 F-44，P3）。

覆盖仍待收紧的五个面：
1. `collaboration_api`：GET `/templates/{id}` 与 `/start` 按模板读权限门（非成员
   不得读他人私有模板，也不得拿他人模板起协作）；
2. `console_annotations`：全局精准回复标注 CRUD/导出收 admin；
3. `channel_config`：通用扫码授权（qrcode / qrcode/status）与全局 ingress 统计收 admin；
4. `media`：`POST /media/save` 按 agent_id 过 Agent 属主门；`GET /media/config` 收 admin；
5. `settings`：`GET /settings/{key}` 收 admin；整表 GET 对非 admin 敏感键脱敏。

纪律：真 FastAPI 路由 + `dependency_overrides` 身份切换 + tmp 落盘，不碰真实数据根。
"""
from __future__ import annotations

import io
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_f44_global_faces_0123456789")

from tests.auth_headers import overrideIdentity  # noqa: E402


def _user(uid: str, role: str = "user") -> dict:
    return {"user_id": uid, "username": uid, "role": role, "neuser_id": uid}


# ---------------------------------------------------------------------------
# 1. collaboration templates 读权限
# ---------------------------------------------------------------------------


@pytest.fixture()
def collabFace(tmp_path, monkeypatch):
    from neurova.api.endpoints import collaboration_api as collabApi
    from neurova.collaboration.collaboration_isolation import CollaborationIsolationManager

    manager = CollaborationIsolationManager(data_dir=str(tmp_path))
    project = manager.create_project(
        name="alice-tpl", owner_id="alice", description="private",
        metadata={"workflow": {"steps": ["a"]}},
    )
    assert project is not None
    monkeypatch.setattr(collabApi, "get_collaboration_manager", lambda: manager)

    app = FastAPI()
    app.include_router(collabApi.router, prefix="/api/v1/collaboration")
    who = {"v": _user("bob")}
    overrideIdentity(app, lambda: dict(who["v"]))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, manager, project, who
    app.dependency_overrides.clear()


def test_collaborationTemplateReadRequiresProjectAccess(collabFace):
    client, _manager, project, who = collabFace
    # 非成员读他人私有模板：不得泄露 workflow/participants
    r = client.get(f"/api/v1/collaboration/templates/{project.project_id}")
    assert r.status_code == 404, f"非成员读私有模板应 404，实得 {r.status_code}: {r.text}"

    who["v"] = _user("alice")
    r = client.get(f"/api/v1/collaboration/templates/{project.project_id}")
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "alice-tpl"

    who["v"] = _user("root", role="admin")
    assert client.get(f"/api/v1/collaboration/templates/{project.project_id}").status_code == 200


def test_collaborationStartCannotBorrowForeignTemplate(collabFace):
    client, manager, project, who = collabFace
    before = len(manager.list_projects())
    r = client.post(
        "/api/v1/collaboration/start",
        json={"template_id": project.project_id, "participants": [], "context": {}},
    )
    assert r.status_code == 404, f"拿他人模板起协作应 404，实得 {r.status_code}: {r.text}"
    assert len(manager.list_projects()) == before, "拒绝后仍创建了新项目"

    who["v"] = _user("alice")
    r = client.post(
        "/api/v1/collaboration/start",
        json={"template_id": project.project_id, "participants": [], "context": {}},
    )
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# 2. console_annotations 全局面收 admin
# ---------------------------------------------------------------------------


@pytest.fixture()
def annotationFace(tmp_path, monkeypatch):
    from neurova.api.endpoints import console_annotations as annApi
    from neurova.core.annotation_store import AnnotationStore

    store = AnnotationStore(db_path=str(tmp_path / "annotations.db"))
    monkeypatch.setattr("neurova.core.annotation_store.get_annotation_store", lambda: store)
    app = FastAPI()
    app.include_router(annApi.router, prefix="/api/v1/knowledge")
    who = {"v": _user("bob")}
    overrideIdentity(app, lambda: dict(who["v"]))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, store, who
    app.dependency_overrides.clear()
    store.close()


def test_annotationsRequireAdmin(annotationFace):
    client, _store, who = annotationFace
    checks = [
        ("get", "/api/v1/knowledge/annotations", None),
        ("post", "/api/v1/knowledge/annotations", {"question": "q", "answer": "a"}),
        ("put", "/api/v1/knowledge/annotations/none", {"answer": "a"}),
        ("delete", "/api/v1/knowledge/annotations/none", None),
        ("get", "/api/v1/knowledge/annotations/export", None),
    ]
    for method, path, body in checks:
        fn = getattr(client, method)
        r = fn(path, json=body) if body is not None else fn(path)
        assert r.status_code == 403, f"{method.upper()} {path} 普通用户应 403，实得 {r.status_code}: {r.text}"

    who["v"] = _user("root", role="admin")
    assert client.get("/api/v1/knowledge/annotations").status_code == 200
    created = client.post("/api/v1/knowledge/annotations", json={"question": "q", "answer": "a"})
    assert created.status_code == 200, created.text
    assert client.get("/api/v1/knowledge/annotations/export").status_code == 200


# ---------------------------------------------------------------------------
# 3. channel_config 扫码授权 / 全局 ingress 统计收 admin
# ---------------------------------------------------------------------------


@pytest.fixture()
def channelFace(monkeypatch):
    from neurova.api.endpoints import channel_config as CC
    from neurova.channels import qrcode_auth

    class _FakeHandler:
        async def fetch_qrcode(self, request):
            return qrcode_auth.QRCodeResult(scan_url="https://example.com/scan", poll_token="tok-1")

        async def poll_status(self, token, request):
            return qrcode_auth.PollResult(status="success", credentials={"app_secret": "secret"})

    monkeypatch.setitem(qrcode_auth.QRCODE_AUTH_HANDLERS, "feishu", _FakeHandler())
    monkeypatch.setattr(CC, "get_channel_manager", lambda: type("_M", (), {"ingress_queue": None})())

    app = FastAPI()
    app.include_router(CC.router, prefix="/api/v1")
    who = {"v": _user("bob")}
    overrideIdentity(app, lambda: dict(who["v"]))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, who
    app.dependency_overrides.clear()


def test_channelGlobalFacesRequireAdmin(channelFace):
    client, who = channelFace
    for path in (
        "/api/v1/channel-configs/feishu/qrcode",
        "/api/v1/channel-configs/feishu/qrcode/status?token=tok-1",
        "/api/v1/channel-configs/ingress/stats",
    ):
        r = client.get(path)
        assert r.status_code == 403, f"普通用户 GET {path} 应 403，实得 {r.status_code}: {r.text}"

    who["v"] = _user("root", role="admin")
    assert client.get("/api/v1/channel-configs/feishu/qrcode").status_code == 200
    assert client.get("/api/v1/channel-configs/feishu/qrcode/status?token=tok-1").status_code == 200
    assert client.get("/api/v1/channel-configs/ingress/stats").status_code == 200


# ---------------------------------------------------------------------------
# 4. media：save 按 agent_id 过属主门；GET /config 收 admin
# ---------------------------------------------------------------------------


@pytest.fixture()
def mediaFace(tmp_path, monkeypatch):
    from neurova.api.endpoints import media as media_module
    from neurova.api import agent_access

    monkeypatch.setattr(media_module, "_INDEX_FILE", str(tmp_path / "media_index.json"))
    monkeypatch.setattr(media_module, "_CONFIG_FILE", str(tmp_path / "media_config.json"))
    monkeypatch.setattr(media_module, "_media_store", {})
    monkeypatch.setitem(media_module._media_config, "storage_path", str(tmp_path / "media_storage"))
    owners = {"alice-agent": "alice", "bob-agent": "bob"}
    monkeypatch.setattr(agent_access, "agentOwnerById", lambda agent_id: owners.get(str(agent_id or "")))

    app = FastAPI()
    app.include_router(media_module.router, prefix="/api/v1/media")
    who = {"v": _user("alice")}
    overrideIdentity(app, lambda: dict(who["v"]))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, media_module, tmp_path, who
    app.dependency_overrides.clear()


def _mediaSave(client, agent_id: str):
    return client.post(
        "/api/v1/media/save",
        files={"file": ("pic.png", io.BytesIO(b"png-bytes"), "image/png")},
        data={"media_type": "image", "agent_id": agent_id},
    )


def test_mediaSaveRejectsForeignAgent(mediaFace):
    client, media_module, tmp_path, who = mediaFace
    r = _mediaSave(client, "bob-agent")
    assert r.status_code == 403, f"向他人 Agent 媒体目录写入应 403，实得 {r.status_code}: {r.text}"
    assert not media_module._media_store, "403 后仍写入索引"
    assert not (tmp_path / "media_storage" / "bob-agent").exists(), "403 后仍创建了他人 Agent 媒体目录"

    r = _mediaSave(client, "alice-agent")
    assert r.status_code == 200, r.text
    assert len(media_module._media_store) == 1

    who["v"] = _user("root", role="admin")
    assert _mediaSave(client, "bob-agent").status_code == 200


def test_mediaConfigReadRequiresAdmin(mediaFace):
    client, _media_module, _tmp, who = mediaFace
    assert client.get("/api/v1/media/config").status_code == 403
    who["v"] = _user("root", role="admin")
    r = client.get("/api/v1/media/config")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["max_file_size"] > 0


# ---------------------------------------------------------------------------
# 5. settings：单键 GET 收 admin；整表读取对非 admin 敏感键脱敏
# ---------------------------------------------------------------------------


@pytest.fixture()
def settingsFace(tmp_path, monkeypatch):
    from neurova.api.endpoints import settings as settings_module
    from neurova.core import app_settings

    monkeypatch.setattr(app_settings, "_settings_path", lambda path=None: path or (tmp_path / "app_settings.json"))
    app_settings.save_app_settings("flat", {"api_key": "sk-secret-123456", "theme": "dark"})

    app = FastAPI()
    app.include_router(settings_module.router, prefix="/api")
    who = {"v": _user("bob")}
    overrideIdentity(app, lambda: dict(who["v"]))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, who
    app.dependency_overrides.clear()


def test_settingsSingleKeyReadRequiresAdmin(settingsFace):
    client, who = settingsFace
    r = client.get("/api/v1/settings/theme")
    assert r.status_code == 403, f"普通用户读单键设置应 403，实得 {r.status_code}: {r.text}"
    who["v"] = _user("root", role="admin")
    r = client.get("/api/v1/settings/theme")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["value"] == "dark"


def test_settingsWholeTableMasksSensitiveKeysForNonAdmin(settingsFace):
    client, who = settingsFace
    r = client.get("/api/v1/settings")
    assert r.status_code == 200, r.text
    assert "sk-secret-123456" not in r.text, "整表读取把敏感键明文回给了普通用户"
    assert r.json()["settings"]["theme"] == "dark"

    who["v"] = _user("root", role="admin")
    r = client.get("/api/v1/settings")
    assert r.status_code == 200, r.text
    assert "sk-secret-123456" in r.text, "管理员应能读到完整设置"
