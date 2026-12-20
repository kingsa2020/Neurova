# -*- coding: utf-8 -*-
"""HS-19 记忆架构文档新鲜度守卫（红灯先行）。

两份权威架构文档必须与当前代码单源事实咬合：
- `docs/01-architecture/02-memory-system.md`：10 记忆类型 / 四元+chat_scope 作用域 /
  七通道 / RRF(k=60 + 次级 0.25) / 重排默认 auto+local_rank / S16 默认 on 与
  promoted-contested / 睡眠归纳默认 on+skip / S1 默认 redact+PII 分级 /
  常驻答案读面 / 版本落盘 / D8 冻结重放 / 合并复核队列持久化 / 单源敏感规则表；
- `docs/01-architecture/memory/retrieval-spine.md`：七通道（6 插件 + 引擎内建 temporal）/
  RRF 参数 / 重排默认 / 最后核对日期；
- 旧评（2026-11-30）§7.2「生产默认仍 legacy」原句保留但加注记标明已被当前代码推翻。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ARCH_DOC = ROOT / "docs" / "01-architecture" / "02-memory-system.md"
SPINE_DOC = ROOT / "docs" / "01-architecture" / "memory" / "retrieval-spine.md"
OLD_EVAL = (
    ROOT / "docs" / "08-research"
    / "reference_ag_vs_neurova_memory_system_evaluation_2026-11-30.md"
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def testBothDocsMarkLastVerifiedDate2026_12_20():
    for path in (ARCH_DOC, SPINE_DOC):
        text = _text(path)
        assert re.search(r"最后核对日期\*{0,2}[：:]\s*2026-12-20", text), (
            f"{path.name} 缺少「最后核对日期: 2026-12-20」"
        )


def testArchDocEnumeratesAllTenMemoryTypesFromCode():
    from neurova.cognitive_layers.memory_layer.models import MemoryType

    values = [member.value for member in MemoryType]
    assert len(values) == 10, f"代码 MemoryType 应 10 值，实得 {len(values)}: {values}"
    text = _text(ARCH_DOC)
    assert "10 种记忆类型" in text, "架构文档未写明 10 种记忆类型"
    missing = [value for value in values if f"`{value}`" not in text]
    assert not missing, f"架构文档缺当前记忆类型: {missing}"


def testArchDocDescribesFourTupleScopeWithChatScope():
    from neurova.collaboration.memory_scope import DIRECT_SCOPE
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    assert normalizeScope(("a", "n", "u", DIRECT_SCOPE)) == ("a", "n", "u", DIRECT_SCOPE)
    text = _text(ARCH_DOC)
    for token in ("agent_id", "neuser_id", "user_id", "chat_scope", "四元"):
        assert token in text, f"架构文档缺作用域事实: {token}"


def testBothDocsListAllSevenRecallChannelsIncludingTemporal():
    from neurova.cognitive_layers.memory_layer.neurova_recall import RecallChannel

    values = [member.value for member in RecallChannel]
    assert len(values) == 7, f"RecallChannel 应 7 值，实得 {values}"
    assert "temporal" in values
    for path in (ARCH_DOC, SPINE_DOC):
        text = _text(path)
        assert "七通道" in text or "7 通道" in text, f"{path.name} 未写明七通道"
        missing = [value for value in values if value not in text]
        assert not missing, f"{path.name} 缺通道: {missing}"


def testBothDocsCarryRrfParametersFromCode():
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    assert NeurovaRecallEngine.RRF_K == 60
    assert NeurovaRecallEngine.RRF_SECONDARY_SCALE == 0.25
    for path in (ARCH_DOC, SPINE_DOC):
        text = _text(path)
        assert "RRF" in text, f"{path.name} 未描述 RRF 融合"
        assert "RRF_SECONDARY_SCALE" in text, f"{path.name} 未写明次级通道降权系数常量"
        assert str(NeurovaRecallEngine.RRF_K) in text
        assert "0.25" in text
        assert "_fusion_score" not in text or "legacy" in text, (
            f"{path.name} 仍把旧 _fusion_score 写成现役主路径"
        )


def testBothDocsMatchRerankDefaultFromCode(monkeypatch):
    from neurova.cognitive_layers.memory_layer.neurova_recall import memoryRerankMode

    monkeypatch.delenv("NEUROVA_MEMORY_RERANK", raising=False)
    assert memoryRerankMode() == "auto"
    for path in (ARCH_DOC, SPINE_DOC):
        text = _text(path)
        for token in ("local_rank", "memoryRerankMode", "auto"):
            assert token in text, f"{path.name} 未写明重排默认事实: {token}"


def testArchDocMatchesDefaultOnGatesAndSecurityDefaults():
    from neurova.cognitive_layers.memory_layer.security import DEFAULT_STORAGE_ACTION
    from neurova.memory_discipline import (
        CONTESTED_RECALL_PENALTY,
        PROMOTED_RECALL_BOOST,
        STATUS_CONTESTED,
        STATUS_PROMOTED,
        disciplineDefaultEnabled,
    )
    from neurova.security.governance_settings import DEFAULTS
    from neurova.security.sensitive_info import SENSITIVE_RULES

    assert DEFAULT_STORAGE_ACTION == "redact"
    assert disciplineDefaultEnabled() is True
    assert PROMOTED_RECALL_BOOST == 1.15
    assert CONTESTED_RECALL_PENALTY == 0.5
    assert DEFAULTS.get("sleep_induction_enabled") is True
    assert len(SENSITIVE_RULES) >= 35

    text = _text(ARCH_DOC)
    required = (
        STATUS_PROMOTED, STATUS_CONTESTED,
        str(PROMOTED_RECALL_BOOST), str(CONTESTED_RECALL_PENALTY),
        "sleep_induction_enabled", "skipped_no_llm",
        DEFAULT_STORAGE_ACTION, "pending",
        "SENSITIVE_RULES", "passesLuhn", "sensitive_policy",
    )
    missing = [token for token in required if token not in text]
    assert not missing, f"架构文档缺默认门控/安全单源事实: {missing}"


def testArchDocDocumentsWiredReadPersistenceAndEvaluationFacts():
    text = _text(ARCH_DOC)
    required = (
        "standing_answers",
        "memory_versions",
        "merge_review_queue",
        "llm_request_ledger",
        "recall_traces",
        "replay_fixture",
        "recall_auto_tune",
        "v17",
    )
    missing = [token for token in required if token not in text]
    assert not missing, f"架构文档缺已接线/落盘/评测事实: {missing}"


def testOldEvaluationLegacyClaimKeepsOriginalAndAddsOverturnedNote():
    if not OLD_EVAL.exists():
        pytest.skip("旧评文档按 .gitignore 本地保留，不随仓库分发")
    text = _text(OLD_EVAL)
    claim = (
        "- R1 生产默认仍为 `legacy`，`rrf` 与重排 provider 按显式开关装配；"
        "不把可选机制的存在表述为默认已启用。"
    )
    assert claim in text, "历史报告原句不得改写（注记追加式）"
    start = text.index("### 7.2 残余边界")
    window = text[start:start + 1800]
    assert "已被当前代码推翻" in window, (
        "旧评 §7.2 引用处缺少「已被当前代码推翻」注记"
    )
    assert "HS-19" in window and 'fusion_mode="rrf"' in window, (
        "注记须给出当前代码据（HS-19 / mem_core.py 生产 fusion_mode=\"rrf\"）"
    )