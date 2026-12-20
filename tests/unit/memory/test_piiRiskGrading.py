"""S1 默认姿态：redact + PII 分级（低风险脱敏、高风险待审）。

默认值翻转与分级判据必须可机验：
- 未设 env 时写入处置默认 redact（不再 log_only 原样落库）；
- 低风险 PII（邮箱/IP）就地脱敏后落库；
- 高风险 PII（手机号/身份证/银行卡）转待审队列，主库不写；
- 同一文本同时命中低/高风险时按最高风险处置。
"""

from __future__ import annotations

import pytest


SECRET = "sk-test-1234567890abcdef"


@pytest.fixture(autouse=True)
def _defaultSecurity(monkeypatch):
    monkeypatch.delenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", raising=False)
    from neurova.cognitive_layers.memory_layer.security import reset_memory_security
    from neurova.memory_admission import setMemoryAdmissionPolicy

    setMemoryAdmissionPolicy("enforce")
    reset_memory_security()
    yield
    reset_memory_security()


def test_default_write_action_is_redact():
    from neurova.cognitive_layers.memory_layer.security import memory_write_action

    assert memory_write_action() == "redact"


def test_default_manager_redacts_secret_before_storage(tmp_path):
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

    manager = MemoryManager(
        db_path=str(tmp_path / "mem.db"), agent_id="agent-a",
        neuser_id="tenant-a", user_id="user-a",
    )
    try:
        memory_id = manager.remember(f"部署凭据 {SECRET}，请记住")
        stored = manager.get_memory(memory_id)
        assert SECRET not in stored["content"]
        assert "[REDACTED:openaiStyleKey]" in stored["content"]
    finally:
        manager.close()


def test_low_risk_pii_is_redacted_in_place():
    from neurova.memory_admission import WRITE_REDACT, decideMemoryWrite

    decision = decideMemoryWrite("联系人邮箱 alice@example.com，机器 IP 10.12.0.7")
    assert decision.action == WRITE_REDACT
    assert "alice@example.com" not in str(decision.content)
    assert "10.12.0.7" not in str(decision.content)


def test_high_risk_pii_goes_to_pending():
    from neurova.memory_admission import WRITE_PENDING, decideMemoryWrite

    for text in (
        "用户手机号 13800138000",
        "身份证号 110101199003071234",
        # HS-20：bank_card 命中加 Luhn 校验，19 位示例卡号换为 Luhn 合法号
        "银行卡 6222021234567890128",
    ):
        decision = decideMemoryWrite(text)
        assert decision.action == WRITE_PENDING, f"高风险 PII 未转待审：{text}"


def test_mixed_pii_takes_highest_risk():
    from neurova.memory_admission import WRITE_PENDING, decideMemoryWrite

    decision = decideMemoryWrite("邮箱 alice@example.com，手机 13800138000")
    assert decision.action == WRITE_PENDING