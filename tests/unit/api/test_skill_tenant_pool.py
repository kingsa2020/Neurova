# -*- coding: utf-8 -*-
"""技能池三隔离（agent / tenant / public）与共享流转契约测试。

需求：
- agent 池：按 agent_id 隔离；
- tenant 池：按租户隔离（目录落 data/tenants/<t%3Aid>/skills），跨租户不可见/不可改；
- public 池：管理员管理，其他租户需从公共池安装进租户池；
- agent → 同租户 tenant：共享副本（血缘）；
- tenant → public：提交待审，管理员审核通过后物化/上架；非管理员不能绕过；
- 执行视图不自动并入 public，只并入 agent/tenant（+ 兼容个人 user 层），
  因此其他租户必须显式安装。
"""

import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_p0_fixes_0123456789")

from neurova.api.endpoints import skill_pool_api
from neurova.api.deps import get_current_user
from neurova.skills import library_service as lib
from neurova.skills.skill_visibility import build_turn_view

BASE = "/api/v1/skill-pool"
ALICE_A = {"user_id": "7", "username": "alice", "role": "user", "tenant_id": "tenantA", "neuser_id": "7"}
BOB_B = {"user_id": "8", "username": "bob", "role": "user", "tenant_id": "tenantB", "neuser_id": "8"}
ADMIN = {"user_id": "9", "username": "root", "role": "admin", "tenant_id": "platform", "neuser_id": "9"}


def _as(client, user):
    client.app.dependency_overrides[get_current_user] = lambda: user


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(lib, "_BASE_DIR", tmp_path)
    monkeypatch.setenv("NEUROVA_AGENT_WORKSPACES_DIR", str(tmp_path))
    monkeypatch.setenv("NEUROVA_SKILL_TRANSFERS", str(tmp_path / "transfers.json"))
    monkeypatch.setenv("NEUROVA_NOTIFICATIONS_PATH", str(tmp_path / "notifications.json"))
    monkeypatch.setenv("NEUROVA_MARKET_CATALOG", str(tmp_path / "catalog.json"))
    monkeypatch.setenv("NEUROVA_MARKET_SUBMISSIONS", str(tmp_path / "submissions.json"))
    lib.reset_libraries_for_tests()
    from neurova.skills.market_store import reset_market_store
    from neurova.skills.market_submissions import reset_market_submission_store
    from neurova.skills.skill_transfers import reset_skill_transfer_store
    import neurova.api.endpoints.notifications as notif_module

    reset_market_store()
    reset_market_submission_store()
    reset_skill_transfer_store()
    notif_module.reset_notification_manager()

    # 中枢登记面替身：a1 属 alice(7)->tenantA
    class _FakeRegistry:
        def get_agent(self, agent_id):
            if agent_id == "a1":
                return {"owner_user_id": "7"}
            return None

    import neurova.api.endpoints.agent as agent_mod
    monkeypatch.setattr(agent_mod, "get_agent_config_manager", lambda: _FakeRegistry())
    # 单一租户解析来源替身（生产是 UserModel + resolveUserDepartment）
    import neurova.api.agent_access as access_mod
    monkeypatch.setattr(access_mod, "agentOwnerDeptRootById", lambda agent_id: "tenantA" if agent_id == "a1" else None)

    a = FastAPI()
    a.include_router(skill_pool_api.router, prefix=BASE)
    client = TestClient(a, raise_server_exceptions=False)
    yield client, tmp_path
    lib.reset_libraries_for_tests()
    reset_market_store()
    reset_market_submission_store()
    reset_skill_transfer_store()
    notif_module.reset_notification_manager()


# ── 1. 存储路由与租户隔离 ─────────────────────────────────


def test_tenant_library_routes_to_isolated_tenant_dir(env):
    _, tmp = env
    key = lib.normalizeTenantKey("tenantA")
    assert key == "t:tenantA"
    assert lib.normalizeTenantKey("t:tenantA") == key
    assert lib.resolve_library_dir(lib.POOL_TENANT, key) == tmp / "tenants" / "t%3AtenantA" / "skills"
    s1 = lib.get_library(lib.POOL_TENANT, key)
    s2 = lib.get_library(lib.POOL_TENANT, key)
    assert s1 is s2
    assert lib.get_library(lib.POOL_TENANT, "t:tenantB") is not s1
    for bad in ("../evil", "a/b", "t:", "t:..", "t:a b"):
        with pytest.raises(ValueError):
            lib.normalizeTenantKey(bad)


def test_pool_library_creates_missing_dir_without_isolation_env(tmp_path, monkeypatch):
    """生产数据根下新建租户库目录必须由库路由建立（不依赖测试隔离 env）。"""
    monkeypatch.setattr(lib, "_BASE_DIR", tmp_path)
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NEUROVA_AGENT_WORKSPACES_DIR", raising=False)
    lib.reset_libraries_for_tests()
    key = lib.normalizeTenantKey("fresh")
    svc = lib.get_library(lib.POOL_TENANT, key)
    ok = svc.register_auto_skill(
        "fresh1", name="Fresh", config={"tool_sequence": ["web_search"]},
        manifest_source="user", pool_type="tenant", owner_user_id=key,
    )
    assert ok
    assert (tmp_path / "tenants" / "t%3Afresh" / "skills" / "manifest.json").exists()
    lib.reset_libraries_for_tests()


def test_tenant_crud_is_isolated_between_tenants(env):
    client, tmp = env
    _as(client, ALICE_A)
    r = client.post(f"{BASE}/tenant/skills", json={
        "name": "租户整理", "description": "d", "category": "工具",
        "config": {"tool_sequence": ["web_search"]},
    })
    assert r.status_code == 200, r.text
    sid = r.json()["skill_id"]
    rows = client.get(f"{BASE}/tenant/skills").json()
    assert [x["skill_id"] for x in rows] == [sid]
    assert rows[0]["scope"] == "tenant" and rows[0]["owner_id"] == "t:tenantA"
    assert (tmp / "tenants" / "t%3AtenantA" / "skills" / "manifest.json").exists()

    _as(client, BOB_B)
    assert client.get(f"{BASE}/tenant/skills").json() == []
    assert client.put(f"{BASE}/tenant/skills/{sid}", json={"name": "篡改"}).status_code == 404
    assert client.delete(f"{BASE}/tenant/skills/{sid}").status_code == 404

    _as(client, ALICE_A)
    assert client.put(f"{BASE}/tenant/skills/{sid}", json={"name": "改名了"}).status_code == 200
    assert client.get(f"{BASE}/tenant/skills").json()[0]["name"] == "改名了"
    assert client.delete(f"{BASE}/tenant/skills/{sid}").status_code == 200


def test_view_includes_tenant_but_not_public_until_installed(env):
    client, _ = env
    _as(client, ALICE_A)
    sid = client.post(f"{BASE}/tenant/skills", json={
        "name": "team_tool", "config": {"tool_sequence": ["web_search"]},
    }).json()["skill_id"]
    pub = lib.get_library("public")
    pub.register_auto_skill("pub_tool", name="pub_tool", config={"tool_sequence": ["file_read"]},
                            manifest_source="user", pool_type="public", owner_user_id="")
    view_a = build_turn_view("a1", "u:7", tenant_key="t:tenantA")
    names_a = set(view_a.skills)
    assert any(getattr(v, "pool", "") == "tenant" for v in view_a.skills.values())
    assert sid in view_a.skills or "team_tool" in names_a
    assert "pub_tool" not in names_a, "公共库只是上架/安装源，不得绕过租户安装直接进执行视图"
    view_b = build_turn_view("b1", "u:8", tenant_key="t:tenantB")
    assert "team_tool" not in view_b.skills and sid not in view_b.skills


# ── 2. agent → 同租户 tenant ──────────────────────────────


def test_agent_skill_share_to_tenant_requires_same_tenant_and_copies(env):
    client, _ = env
    agent_svc = lib.get_library("agent", "a1")
    agent_svc.register_auto_skill(
        "gen_tool", name="Gen Tool", description="进化产物", version="1.0.0",
        config={"tool_sequence": ["web_search", "file_read"]},
        manifest_source="user", pool_type="agent", owner_user_id="a1",
    )
    _as(client, ALICE_A)
    r = client.post(f"{BASE}/agent/a1/skills/gen_tool/share-to-tenant")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["scope"] == "tenant"
    assert r.json()["data"]["owner_id"] == "t:tenantA"
    dst = lib.get_library("tenant", "t:tenantA").get_skill_info("gen_tool")
    assert dst is not None
    tf = (dst.get("manifest") or {}).get("config", {}).get("transferred_from")
    assert tf == {"pool": "agent", "owner": "a1", "skill_id": "gen_tool"}
    # 其他租户不可见
    assert lib.get_library("tenant", "t:tenantB").get_skill_info("gen_tool") is None

    # 跨租户/非属主不能触发（Bob 非 a1 属主）
    _as(client, BOB_B)
    assert client.post(f"{BASE}/agent/a1/skills/gen_tool/share-to-tenant").status_code == 403


def test_transfer_type_agent_to_tenant_same_flow(env):
    """兼容统一 /transfers 入口：agent_to_tenant 直接共享到同租户（无需确认卡）。"""
    client, _ = env
    agent_svc = lib.get_library("agent", "a1")
    agent_svc.register_auto_skill(
        "gen_tool", name="Gen Tool", config={"tool_sequence": ["web_search"]},
        manifest_source="user", pool_type="agent", owner_user_id="a1",
    )
    _as(client, ALICE_A)
    r = client.post(f"{BASE}/transfers", json={
        "transfer_type": "agent_to_tenant", "skill_id": "gen_tool",
        "src_pool": "agent", "src_owner": "a1",
    })
    assert r.status_code == 200, r.text
    assert r.json()["data"]["scope"] == "tenant"
    assert lib.get_library("tenant", "t:tenantA").get_skill_info("gen_tool") is not None
    assert lib.get_library("tenant", "t:tenantB").get_skill_info("gen_tool") is None


# ── 3. tenant → public（提交-审核-物化）与其他租户安装 ─────


def test_tenant_skill_submit_requires_admin_approval_then_public_and_install(env):
    client, _ = env
    _as(client, ALICE_A)
    sid = client.post(f"{BASE}/tenant/skills", json={
        "name": "租户共享技能", "description": "租户出品", "version": "1.0.0",
        "config": {"tool_sequence": ["web_search"], "category": "研究"},
    }).json()["skill_id"]

    r = client.post(f"{BASE}/skills/submit", json={
        "skill_id": "tenant_pub_tool", "name": "x", "version": "0.1.0",
        "source_pool": "tenant", "pool_skill_id": sid,
    })
    assert r.status_code == 200, r.text
    sub_id = r.json()["data"]["id"]
    # 审批前公共库/市场目录均无条目
    assert lib.get_library("public").get_skill_info("tenant_pub_tool") is None

    # 非管理员不能审批
    _as(client, ALICE_A)
    denied = client.post(f"{BASE}/skill-submissions/{sub_id}/review", json={"approve": True})
    assert denied.status_code == 403

    _as(client, ADMIN)
    pending = client.get(f"{BASE}/skill-submissions").json()["data"]["items"]
    assert any(x["id"] == sub_id and x["status"] == "pending" for x in pending)
    approved = client.post(f"{BASE}/skill-submissions/{sub_id}/review", json={"approve": True})
    assert approved.status_code == 200, approved.text
    pub_info = lib.get_library("public").get_skill_info("tenant_pub_tool")
    assert pub_info is not None
    assert ((pub_info.get("manifest") or {}).get("config") or {}).get("tool_sequence") == ["web_search"]
    assert pub_info["name"] == "租户共享技能" and pub_info["version"] == "1.0.0"

    # 其他租户需安装：Bob 的租户池在安装前没有该技能，视图也不自动含有
    _as(client, BOB_B)
    assert lib.get_library("tenant", "t:tenantB").get_skill_info("tenant_pub_tool") is None
    assert "tenant_pub_tool" not in build_turn_view("b1", "u:8", tenant_key="t:tenantB").skills
    installed = client.post(f"{BASE}/tenant/skills/tenant_pub_tool/from-public")
    assert installed.status_code == 200, installed.text
    assert installed.json()["data"]["applied"] in ("created", "upgraded")
    copy = lib.get_library("tenant", "t:tenantB").get_skill_info("tenant_pub_tool")
    assert copy is not None
    tf = (copy.get("manifest") or {}).get("config", {}).get("transferred_from")
    assert tf and tf["pool"] == "public"
    view_b = build_turn_view("b1", "u:8", tenant_key="t:tenantB")
    assert any(v.skill_id == "tenant_pub_tool" and v.pool == "tenant" for v in view_b.skills.values())


def test_tenant_submit_unknown_source_404(env):
    client, _ = env
    _as(client, ALICE_A)
    r = client.post(f"{BASE}/skills/submit", json={
        "skill_id": "ghost", "name": "Ghost", "source_pool": "tenant", "pool_skill_id": "ghost",
    })
    assert r.status_code == 404, r.text


def test_tenant_submit_invalid_tenant_identity_400(env):
    client, _ = env
    _as(client, {"user_id": "7", "username": "alice", "role": "user", "tenant_id": "bad/tenant", "neuser_id": "7"})
    r = client.post(f"{BASE}/skills/submit", json={
        "skill_id": "ghost", "name": "Ghost", "source_pool": "tenant", "pool_skill_id": "ghost",
    })
    assert r.status_code == 400, r.text


def test_tenant_convenience_submit_public_route(env):
    client, _ = env
    _as(client, ALICE_A)
    sid = client.post(f"{BASE}/tenant/skills", json={
        "name": "快捷上架技能", "config": {"tool_sequence": ["web_search"]},
    }).json()["skill_id"]
    r = client.post(f"{BASE}/tenant/skills/{sid}/submit-public")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "pending"
    assert r.json()["data"]["source_pool"] == "tenant"
    assert lib.get_library("public").get_skill_info(sid) is None


def test_resolveTenantKey_helper():
    from neurova.skills.skill_visibility import resolveTenantKey

    assert resolveTenantKey("tenantA") == "t:tenantA"
    assert resolveTenantKey("t:tenantA") == "t:tenantA"
    assert resolveTenantKey("") is None
    assert resolveTenantKey("bad/tenant") is None


# ── 4. 公共技能池管理员管理 ────────────────────────────────


def test_public_pool_admin_crud_only(env):
    client, _ = env
    _as(client, ALICE_A)
    assert client.post(f"{BASE}/public", json={"name": "管理员技能"}).status_code == 403
    _as(client, ADMIN)
    r = client.post(f"{BASE}/public", json={
        "skill_id": "admin-pub", "name": "管理员技能", "description": "d",
        "config": {"tool_sequence": ["web_search"]},
    })
    assert r.status_code == 200, r.text
    sid = r.json()["skill_id"]
    assert sid == "admin-pub"
    assert any(x["skill_id"] == sid for x in client.get(f"{BASE}/public").json())
    assert client.put(f"{BASE}/public/{sid}", json={"name": "管理员改名"}).status_code == 200
    assert client.get(f"{BASE}/public/{sid}").json()["name"] == "管理员改名"
    assert client.delete(f"{BASE}/public/{sid}").status_code == 200
    assert client.get(f"{BASE}/public/{sid}").status_code == 404
