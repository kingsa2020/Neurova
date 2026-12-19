from __future__ import annotations

import json

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer import security as securityModule
import neurova.memory_admission as admission
from neurova.memory.pending_memory import PendingMemoryStore


@pytest.fixture
def redactManager(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "redact")
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    securityModule.reset_memory_security()
    manager = MemoryManager(
        db_path=str(tmp_path / "memory.db"), agent_id="agent-a",
        neuser_id="tenant-a", user_id="user-a",
    )
    yield manager
    manager.close()
    securityModule.reset_memory_security()


def test_redact_mode_rewrites_secret_before_storage_and_recall(redactManager):
    secret = "sk-test-1234567890abcdef"
    memory_id = redactManager.remember(f"部署凭据 {secret}，请记住。")
    stored = redactManager.get_memory(memory_id)
    assert secret not in stored["content"]
    assert "[REDACTED:openaiStyleKey]" in stored["content"]
    recalled = redactManager.recall("部署密钥", limit=3)
    assert all(secret not in str(item.get("content") or "") for item in recalled)


def test_redact_mode_redacts_low_risk_pii_in_place(redactManager):
    """邮箱/IP 属低风险 PII：就地脱敏后照常落库，不进待审。"""
    memory_id = redactManager.remember("联系人邮箱是 alice@example.com，IP 10.0.0.8")
    stored = redactManager.get_memory(memory_id)
    assert "alice@example.com" not in stored["content"]
    assert "10.0.0.8" not in stored["content"]
    assert redactManager.get_stats()["total_memories"] == 1


def test_redact_mode_sends_high_risk_pii_to_scoped_pending(redactManager, tmp_path, monkeypatch):
    """手机号属高风险 PII：主库不写，进四元作用域待审队列。"""
    store = PendingMemoryStore(str(tmp_path / "pending.db"))
    monkeypatch.setattr("neurova.memory.pending_memory.get_pending_memory_store", lambda: store)
    try:
        with pytest.raises(admission.MemoryAdmissionPending) as raised:
            redactManager.remember("用户手机号 13800138000")
        rows = store.list_pending(scope=("agent-a", "tenant-a", "user-a", "direct"))
        assert len(rows) == 1
        assert rows[0]["id"] == raised.value.pending_id
        assert rows[0]["sensitive_rule"] == "phone"
        assert redactManager.get_stats()["total_memories"] == 0
        with pytest.raises(ValueError, match="allow_sensitive"):
            store.confirm(
                rows[0]["id"],
                lambda content, category, memory_type: redactManager.remember(
                    content, category=category, memory_type=memory_type,
                ),
            )
        memory_id = store.confirm(
            rows[0]["id"],
            lambda content, category, memory_type: redactManager.remember(
                content, category=category, memory_type=memory_type,
            ),
            allow_sensitive=True,
            decided_by="admin-a",
        )
        assert memory_id["memory_id"]
        assert redactManager.get_stats()["total_memories"] == 1
    finally:
        store.close()


def test_payload_sanitizer_rewrites_sensitive_dictionary_keys(redactManager):
    secret = "sk-test-1234567890abcdef"
    safe, payload = admission.sanitizeMemoryPayload(
        {f"密钥 {secret}": {"nested": "clean"}}, origin="test",
    )
    assert safe is True
    assert secret not in str(payload)
    assert "[REDACTED:openaiStyleKey]" in str(payload)
    assert payload["密钥 [REDACTED:openaiStyleKey]"] == {"nested": "clean"}


def test_remember_sanitizes_metadata_values_and_keys(redactManager):
    secret = "sk-test-1234567890abcdef"
    memory_id = redactManager.remember(
        "普通记忆",
        metadata={f"密钥 {secret}": f"备用凭据 {secret}", "nested": {"v": "clean"}},
    )
    stored = redactManager.get_memory(memory_id)
    payload = json.dumps(stored["metadata"], ensure_ascii=False)
    assert secret not in payload
    assert "[REDACTED:openaiStyleKey]" in payload
    assert stored["metadata"]["nested"]["v"] == "clean"


def test_remember_rejects_pii_in_metadata_without_writing_row(redactManager):
    with pytest.raises(admission.MemoryAdmissionRejected):
        redactManager.remember("普通记忆", metadata={"contact": "13800138000"})
    assert redactManager.get_stats()["total_memories"] == 0


def test_update_sanitizes_metadata_before_persistence(redactManager):
    secret = "sk-test-1234567890abcdef"
    memory_id = redactManager.remember("普通记忆")
    assert redactManager.update_memory(
        memory_id, metadata={f"密钥 {secret}": f"备用凭据 {secret}"},
    ) is True
    stored = redactManager.get_memory(memory_id)
    assert secret not in json.dumps(stored["metadata"], ensure_ascii=False)
    assert "[REDACTED:openaiStyleKey]" in json.dumps(stored["metadata"], ensure_ascii=False)


@pytest.mark.asyncio
async def test_add_api_maps_metadata_rejection_to_validation(redactManager, monkeypatch):
    from neurova.api.endpoints.memory import crud
    from neurova.api.endpoints.memory.base import AddMemoryRequest
    from neurova.interfaces.api_standard import APIError, ErrorCodes

    monkeypatch.setattr(crud, "get_memory_manager", lambda *_: redactManager)
    with pytest.raises(APIError) as raised:
        await crud.add_memory(
            AddMemoryRequest(content="普通记忆", metadata={"contact": "13800138000"}),
            user={"id": "user-a", "role": "admin"},
        )
    assert raised.value.code == ErrorCodes.VALIDATION_ERROR
    assert redactManager.get_stats()["total_memories"] == 0


@pytest.mark.asyncio
async def test_update_api_maps_metadata_rejection_to_validation(redactManager):
    from neurova.api.endpoints.memory import crud
    from neurova.interfaces.api_standard import APIError, ErrorCodes

    memory_id = redactManager.remember("普通记忆")
    with pytest.raises(APIError) as raised:
        await crud._updateEntry(
            redactManager, memory_id, {"metadata": {"contact": "13800138000"}}, True,
        )
    assert raised.value.code == ErrorCodes.VALIDATION_ERROR
    assert redactManager.get_memory(memory_id)["metadata"].get("contact") is None


def test_room_sensitive_write_queues_candidate_in_room_scope(redactManager, tmp_path, monkeypatch):
    store = PendingMemoryStore(str(tmp_path / "room-pending.db"))
    monkeypatch.setattr("neurova.memory.pending_memory.get_pending_memory_store", lambda: store)
    try:
        with pytest.raises(admission.MemoryAdmissionPending):
            redactManager.remember(
                "用户手机号 13800138000", metadata={"chat_scope": "room:r"},
            )
        rows = store.list_pending(scope=("agent-a", "tenant-a", "user-a", "room:r"))
        assert len(rows) == 1
        assert store.list_pending(scope=("agent-a", "tenant-a", "user-a", "direct")) == []
    finally:
        store.close()


def test_redact_mode_blocks_private_key_material(redactManager):
    with pytest.raises(admission.MemoryAdmissionRejected):
        redactManager.remember("-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----")
    assert redactManager.get_stats()["total_memories"] == 0


def test_redact_mode_rewrites_connection_string(redactManager):
    connection = "postgresql://user:pass@db.example.com:5432/app"
    memory_id = redactManager.remember(f"数据库连接是 {connection}")
    stored = redactManager.get_memory(memory_id)
    assert connection not in stored["content"]
    assert "[REDACTED:connectionString]" in stored["content"]


def test_secret_rules_are_projected_from_shared_single_source():
    import neurova.memory_admission as admission
    from neurova.security.sensitive_info import SENSITIVE_RULES

    sharedPatterns = {id(rule.pattern) for rule in SENSITIVE_RULES}
    assert not hasattr(admission, "_SENSITIVE_PATTERN_SPEC")
    assert admission.SENSITIVE_KEY_PATTERNS
    assert all(id(pattern.regex) in sharedPatterns for pattern in admission.SENSITIVE_KEY_PATTERNS)


def test_import_job_payload_is_sanitized_before_enqueue(redactManager, tmp_path, monkeypatch):
    import json

    from neurova.api.endpoints.memory_enhancement import _prepareMemoryImport

    store = PendingMemoryStore(str(tmp_path / "pending.db"))
    monkeypatch.setattr("neurova.memory.pending_memory.get_pending_memory_store", lambda: store)
    secret = "sk-test-1234567890abcdef"
    try:
        prepared, errors = _prepareMemoryImport(
            [
                {"content": f"部署凭据 {secret}"},
                {"content": "联系人邮箱是 alice@example.com"},
                {"content": "用户手机号 13800138000"},
                {"content": "普通记忆"},
            ],
            ("agent-a", "tenant-a", "user-a", "direct"),
        )
        payload = json.dumps(prepared, ensure_ascii=False)
        assert secret not in payload
        assert "alice@example.com" not in payload
        assert "13800138000" not in payload
        assert "[REDACTED:openaiStyleKey]" in payload
        assert prepared[-1]["content"] == "普通记忆"
        assert len(errors) == 1 and "pending_id=" in errors[0]
    finally:
        store.close()


def test_import_metadata_is_sanitized_before_enqueue(redactManager):
    import json

    from neurova.api.endpoints.memory_enhancement import _prepareMemoryImport

    secret = "sk-test-1234567890abcdef"
    prepared, errors = _prepareMemoryImport(
        [{"content": "普通记忆", "metadata": {"note": f"密钥 {secret}", "nested": {"v": "clean"}}}],
        ("agent-a", "tenant-a", "user-a", "direct"),
    )
    payload = json.dumps(prepared, ensure_ascii=False)
    assert errors == []
    assert secret not in payload
    assert "[REDACTED:openaiStyleKey]" in payload
    assert prepared[0]["metadata"]["nested"]["v"] == "clean"


def test_import_metadata_pii_is_rejected_before_enqueue(redactManager):
    import json

    from neurova.api.endpoints.memory_enhancement import _prepareMemoryImport

    prepared, errors = _prepareMemoryImport(
        [{"content": "普通记忆", "metadata": {"contact": "13800138000"}}],
        ("agent-a", "tenant-a", "user-a", "direct"),
    )
    assert prepared == []
    assert len(errors) == 1
    assert "13800138000" not in json.dumps(errors, ensure_ascii=False)


def test_import_and_update_use_the_same_redact_gate(redactManager):
    from neurova.memory_ingest.bundle.records import MemoryRecord

    secret = "sk-test-1234567890abcdef"
    record = MemoryRecord(
        identity_key="m-1", content=f"导入凭据 {secret}", memory_type="semantic",
        category="general", origin="owner", importance=60.0,
        ts="2026-11-30T00:00:00+00:00",
    )
    outcome = redactManager.import_memories(
        [record], ingest_run_id="run-1", owner_user_id="owner-a",
    )
    assert outcome["added"] == 1
    imported = next(iter(redactManager._memories.values()))
    assert secret not in imported.content
    assert "[REDACTED:openaiStyleKey]" in imported.content

    plain_id = redactManager.remember("普通记忆")
    assert redactManager.update_memory(plain_id, content=f"更新凭据 {secret}")
    updated = redactManager.get_memory(plain_id)
    assert secret not in updated["content"]
    assert "[REDACTED:openaiStyleKey]" in updated["content"]


def test_plan_hashes_the_same_redacted_content_as_apply(redactManager, tmp_path):
    from tests.unit.memory_ingest.test_intake import _write_bundle
    from neurova.memory_ingest.bundle.records import MemoryRecord
    from neurova.memory_ingest.intake import plan_bundle

    secret = "sk-test-1234567890abcdef"
    root = _write_bundle(tmp_path, [], [{
        "identity_key": "m-1", "content": f"导入凭据 {secret}",
        "memory_type": "semantic", "category": "general", "origin": "owner",
        "importance": 60.0, "ts": "2026-11-30T00:00:00+00:00",
    }])
    redactManager.import_memories(
        [MemoryRecord(
            identity_key="m-1", content=f"导入凭据 {secret}", memory_type="semantic",
            category="general", origin="owner", importance=60.0,
            ts="2026-11-30T00:00:00+00:00",
        )],
        ingest_run_id="run-1", owner_user_id="owner-a",
    )
    plan = plan_bundle(
        root, manager=redactManager, agent_id="agent-a", owner_user_id="owner-a",
    )
    assert plan.new_memories == ()
    assert len(plan.skipped_memories) == 1


def test_default_secret_policy_still_rejects(redactManager, monkeypatch):
    monkeypatch.setenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "log_only")
    securityModule.reset_memory_security()
    admission.installMemoryAdmission(redactManager)
    with pytest.raises(admission.MemoryAdmissionRejected):
        redactManager.remember("token=supersecretvalue")
    assert redactManager.get_stats()["total_memories"] == 0


def test_non_redact_policy_rejects_update_and_import(redactManager, monkeypatch):
    from neurova.memory_ingest.bundle.records import MemoryRecord

    monkeypatch.setenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "log_only")
    securityModule.reset_memory_security()
    plain_id = redactManager.remember("普通记忆")
    with pytest.raises(admission.MemoryAdmissionRejected):
        redactManager.update_memory(plain_id, content="token=supersecretvalue")
    assert redactManager.get_memory(plain_id)["content"] == "普通记忆"

    record = MemoryRecord(
        identity_key="m-secret", content="token=supersecretvalue",
        memory_type="semantic", category="general", origin="owner", importance=60.0,
        ts="2026-11-30T00:00:00+00:00",
    )
    with pytest.raises(admission.MemoryAdmissionRejected):
        redactManager.import_memories([record], ingest_run_id="run-secret")
    assert all(memory.content != "token=supersecretvalue" for memory in redactManager._memories.values())
