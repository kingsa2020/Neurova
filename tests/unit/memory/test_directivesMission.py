# -*- coding: utf-8 -*-
"""HS-15 指令/使命硬规则红灯/守卫测试。

覆盖：
1. memory 域 v17 迁移建表 agent_directives（四元作用域 + kind/tags/priority/enabled）；
2. 作用域与 tag 匹配生效：带 tags 条目仅匹配对应请求 tags，无 tags 条目始终生效；
3. 跨作用域严格隔离（Bob/其他 chat_scope 不可见 Alice 配置）；
4. 硬规则优先于软性格：build_system_prompt 中硬规则段位于「## 性格特征」之前，
   defaultSystemPipeline 注入 directives_mission 段；
5. 冲突显式报告（directive 互斥 + directive 与软性格冲突）且不静默覆盖；
6. 默认未配置/清配置后：build_system_prompt 与 pipeline instructions 逐字节同旧；
7. 审计脱敏：配置写入记审计且不含密钥/手机号原文；
8. HTTP 读写面：PUT/GET /api/v1/memory/directives 作用域隔离 + 非法 chat_scope 422。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import create_access_token
from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(120)

SCOPE_ALICE = ("agent-dir", "tenant-1", "alice", "direct")
SCOPE_BOB = ("agent-dir", "tenant-1", "bob", "direct")
SCOPE_ROOM = ("agent-dir", "tenant-1", "alice", "room:r1")


def _makeManager(tmp_path, agent_id: str = "agent-dir") -> MemoryManager:
    return MemoryManager(
        db_path=str(tmp_path / "dir.db"),
        agent_id=agent_id,
        enable_buffer=False,
    )


def _authHeaders(user_id: str = "alice", neuser_id: str = "tenant-1") -> dict:
    return {
        "Authorization": "Bearer "
        + create_access_token({
            "sub": user_id,
            "user_id": user_id,
            "neuser_id": neuser_id,
            "tenant_id": neuser_id,
            "username": user_id,
            "role": "user",
        })
    }


def test_migrationV17CreatesAgentDirectivesTable(tmp_path):
    """memory 域 v17 additive 迁移必须创建 agent_directives 表与作用域索引。"""
    import sqlite3

    manager = _makeManager(tmp_path)
    conn = sqlite3.connect(manager._persist_db_path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "agent_directives" in tables
        cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_directives)")}
        assert {
            "directive_id", "agent_id", "neuser_id", "user_id", "chat_scope",
            "kind", "text", "tags_json", "priority", "enabled", "created_at", "updated_at",
        } <= cols
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver >= 17
    finally:
        conn.close()


def test_scopeAndTagMatchingAndCrossScopeIsolation(tmp_path):
    """作用域/tag 匹配生效；跨作用域（Bob/room）不可见。"""
    from neurova.cognitive_layers.memory_layer.directives_mission import (
        resolveDirectivesForTurn,
        setDirectivesForScope,
    )

    manager = _makeManager(tmp_path)
    setDirectivesForScope(
        manager,
        scope=SCOPE_ALICE,
        directives=[
            {"text": "回答保持简洁", "priority": 10},
            {"text": "部署前必须检查数据库备份", "tags": ["deploy"], "priority": 8},
            {"text": "代码示例必须标注文件路径", "tags": ["coding"], "priority": 6},
        ],
        mission="成为可靠的工程助手",
        operator="alice",
    )
    setDirectivesForScope(
        manager,
        scope=SCOPE_BOB,
        directives=[{"text": "Bob 专属：只说法语"}],
        mission="Bob mission",
        operator="bob",
    )

    # Alice + deploy tag：命中无 tags 全局 + deploy 条目，不命中 coding
    withDeploy = resolveDirectivesForTurn(manager, scope=SCOPE_ALICE, tags=["deploy"])
    textsDeploy = [d["text"] for d in withDeploy["directives"]]
    assert textsDeploy == ["回答保持简洁", "部署前必须检查数据库备份"]
    assert withDeploy["mission"] == "成为可靠的工程助手"
    assert withDeploy["section"]
    assert "## 硬性指令" in withDeploy["section"]
    assert "## 使命" in withDeploy["section"]

    # Alice 无 tags 请求：仅无 tags 全局条目生效
    plain = resolveDirectivesForTurn(manager, scope=SCOPE_ALICE, tags=None)
    assert [d["text"] for d in plain["directives"]] == ["回答保持简洁"]

    # Bob 作用域只见 Bob 自己的，看不见 Alice
    bob = resolveDirectivesForTurn(manager, scope=SCOPE_BOB, tags=["deploy"])
    assert [d["text"] for d in bob["directives"]] == ["Bob 专属：只说法语"]
    assert bob["mission"] == "Bob mission"
    assert all("Alice" not in d["text"] and "部署" not in d["text"] for d in bob["directives"])

    # Alice 的 room 作用域未配置 → 空（跨 chat_scope 隔离）
    room = resolveDirectivesForTurn(manager, scope=SCOPE_ROOM, tags=["deploy"])
    assert room["directives"] == [] and room["mission"] == "" and room["section"] == ""


def test_hardRulePrecedenceOverSoftPersonalityAndConflictReporting(tmp_path):
    """硬规则优先于软性格且冲突显式报告（不静默覆盖）。"""
    from neurova.cognitive_layers.memory_layer.directives_mission import (
        detectDirectiveConflicts,
        resolveDirectivesForTurn,
        setDirectivesForScope,
    )

    manager = _makeManager(tmp_path)
    setDirectivesForScope(
        manager,
        scope=SCOPE_ALICE,
        directives=[
            {"text": "禁止使用夸张表情符号", "priority": 10},
            {"text": "允许使用夸张表情符号", "priority": 5},
        ],
        mission="安全可靠地协助用户",
        operator="alice",
    )
    resolved = resolveDirectivesForTurn(
        manager,
        scope=SCOPE_ALICE,
        personality="性格活泼，喜欢使用夸张表情符号",
        soul="你是一个友好的助手",
    )
    # 不静默覆盖：两条 directive 都保留，且冲突被显式报告
    assert len(resolved["directives"]) == 2
    assert resolved["conflicts"], "互斥硬规则未报告冲突"
    assert any(c["kind"] == "directive_conflict" for c in resolved["conflicts"])
    assert any(c["kind"] == "soft_conflict" for c in resolved["conflicts"])
    assert "[硬规则冲突提示]" in resolved["section"]

    # 单独校验软性格冲突检测
    softConflicts = detectDirectiveConflicts(
        [{"directive_id": "d1", "text": "不得使用夸张表情符号"}],
        personality="平时喜欢使用夸张表情符号",
        soul="",
    )
    assert any(c["kind"] == "soft_conflict" and c["directive_id"] == "d1" for c in softConflicts)


def test_unconfiguredAndClearedOutputByteIdenticalAndHardRuleBeforePersonality(tmp_path):
    """默认未配置=输出逐字节同旧；配置后硬规则段位于性格段之前；清配置回退旧输出。"""
    from neurova.cognitive_layers.memory_layer.directives_mission import (
        clearDirectivesForScope,
        setDirectivesForScope,
    )
    from neurova.context.orchestrator import ContextOrchestrator
    from neurova.context.processor_pipeline import defaultSystemPipeline

    manager = _makeManager(tmp_path)
    agent = SimpleNamespace(
        agent_id="agent-dir",
        config=SimpleNamespace(agent_id="agent-dir", soul="你是测试助手", personality="温和友好",
                               constitution="遵守规范", behavior_rules=[], workspace_path=""),
        soul="你是测试助手",
        personality="温和友好",
        config_personality_traits="",
        config_constitution_rules="",
        memory_manager=manager,
        conversation_history=[],
        current_session_id="sess-dir",
    )
    orch = ContextOrchestrator(agent_ref=agent, use_pool=False)

    baselinePrompt = orch.build_system_prompt()
    baselinePipe = defaultSystemPipeline().assemble(orch)
    assert "## 硬性指令" not in baselinePrompt
    assert baselinePipe.sections.get("directives_mission") == ""
    assert baselinePipe.sections["directives_mission"] not in baselinePipe.instructions

    setDirectivesForScope(
        manager,
        scope=SCOPE_ALICE,
        directives=[{"text": "涉及财务数据时必须提示人工复核"}],
        mission="保障数据安全",
        operator="alice",
    )
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        configuredPrompt = orch.build_system_prompt()
        configuredPipe = defaultSystemPipeline().assemble(orch)
    assert "## 硬性指令" in configuredPrompt
    assert "涉及财务数据时必须提示人工复核" in configuredPrompt
    assert "## 使命" in configuredPrompt
    assert configuredPrompt.index("## 硬性指令") < configuredPrompt.index("## 性格特征"), (
        "硬规则段必须位于软性格段之前"
    )
    assert "directives_mission" in configuredPipe.sections
    assert "涉及财务数据时必须提示人工复核" in configuredPipe.sections["directives_mission"]

    # 清配置后回退逐字节同旧
    clearDirectivesForScope(manager, scope=SCOPE_ALICE)
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        clearedPrompt = orch.build_system_prompt()
        clearedPipe = defaultSystemPipeline().assemble(orch)
    assert clearedPrompt == baselinePrompt
    assert clearedPipe.instructions == baselinePipe.instructions


def test_auditIsRedactedAndContainsNoRawSecrets(tmp_path, monkeypatch):
    """配置写入记审计且脱敏，不含密钥/手机号原文。"""
    from neurova.cognitive_layers.memory_layer.directives_mission import (
        setDirectivesForScope,
    )

    captured = []

    class _FakeAudit:
        def log_config_change(self, user_id, config_key, old_value=None, new_value=None):
            captured.append({
                "user_id": user_id, "config_key": config_key,
                "old_value": old_value, "new_value": new_value,
            })
            return True

    import neurova.security.audit_logger as auditMod

    monkeypatch.setattr(auditMod, "get_audit_logger", lambda: _FakeAudit())

    manager = _makeManager(tmp_path)
    secretKey = "sk-secret1234567890abcdef1234567890"
    secretPhone = "13900139000"
    setDirectivesForScope(
        manager,
        scope=SCOPE_ALICE,
        directives=[{"text": f"严禁泄露密钥 {secretKey} 与手机号 {secretPhone}"}],
        mission="安全",
        operator="alice",
    )
    assert captured, "配置写入未记审计"
    blob = repr(captured)
    assert secretKey not in blob, "审计泄露了原始密钥"
    assert secretPhone not in blob, "审计泄露了原始手机号"
    storedTexts = [
        row[0]
        for row in manager._persist_conn.execute(
            "SELECT text FROM agent_directives"
        ).fetchall()
    ]
    storedBlob = "\n".join(str(text) for text in storedTexts)
    assert secretKey not in storedBlob, "指令落库泄露了原始密钥"
    assert secretPhone not in storedBlob, "指令落库泄露了原始手机号"


def test_httpDirectivesEndpointsScopedAndClearable(tmp_path, monkeypatch):
    """HTTP 读写面：PUT/GET 按作用域隔离、非法 chat_scope 422、清空配置即回退。"""
    monkeypatch.setenv("NEUROVA_JWT_SECRET_KEY", "hs15_http_test_secret_0123456789")
    from neurova.api.endpoints.memory import directives as apiMod

    manager = _makeManager(tmp_path, agent_id="default")
    monkeypatch.setattr(apiMod, "_get_memory_manager", lambda agent_id, user: manager)
    app = FastAPI()
    app.include_router(apiMod.router, prefix="/api/v1/memory")
    client = TestClient(app)

    putResp = client.put(
        "/api/v1/memory/directives?agent_id=default&chat_scope=direct",
        json={
            "directives": [{"text": "永远优先核实数据来源"}],
            "mission": "做可信记忆助手",
        },
        headers=_authHeaders("alice", "tenant-1"),
    )
    assert putResp.status_code == 200, putResp.text
    putBody = putResp.json()["data"]
    assert "永远优先核实数据来源" in repr(putBody)

    getAlice = client.get(
        "/api/v1/memory/directives?agent_id=default&chat_scope=direct",
        headers=_authHeaders("alice", "tenant-1"),
    )
    assert getAlice.status_code == 200
    assert "永远优先核实数据来源" in repr(getAlice.json())

    # Bob 不同用户作用域不可见 Alice 配置
    getBob = client.get(
        "/api/v1/memory/directives?agent_id=default&chat_scope=direct",
        headers=_authHeaders("bob", "tenant-1"),
    )
    assert getBob.status_code == 200
    assert "永远优先核实数据来源" not in repr(getBob.json())

    # 非法 chat_scope 422
    bad = client.get(
        "/api/v1/memory/directives?agent_id=default&chat_scope=bad_scope",
        headers=_authHeaders("alice", "tenant-1"),
    )
    assert bad.status_code == 422

    # 清空配置即回退
    clearResp = client.put(
        "/api/v1/memory/directives?agent_id=default&chat_scope=direct",
        json={"directives": [], "mission": ""},
        headers=_authHeaders("alice", "tenant-1"),
    )
    assert clearResp.status_code == 200
    afterClear = client.get(
        "/api/v1/memory/directives?agent_id=default&chat_scope=direct",
        headers=_authHeaders("alice", "tenant-1"),
    )
    assert afterClear.status_code == 200
    dataAfter = afterClear.json().get("data") or {}
    assert dataAfter.get("directives") == [] and not dataAfter.get("mission")
