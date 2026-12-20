# -*- coding: utf-8 -*-
"""HS-10 写入质量六维校验与事件时间抽取（蒸馏 + 主写链路）。

覆盖：
1. 单源事件时间抽取（明确绝对/相对日期、模糊时间低置信拒写、负例不误抽、开关回退）；
2. 蒸馏写入质量六维校验（必然性/选择性/归属说话人/不臆造日期/原语言/置信度）；
3. 蒸馏结构化 eventTime{occurredAt?, start?, end?, confidence} → pending → confirm 落 occurred_at；
4. 主写链路 MemoryManager.remember 与 HTTP POST /api/v1/memory：
   - 明确事件时间落 occurred_at 且不覆盖既有 mentioned_at；
   - 无日期保持 mentioned_at（不臆造）；
   - 低置信/模糊时间退化 mentioned_at 并记 eventTimeConfidence；
   - 接 T2 temporal 通道按事件时间窗命中（写入→读取闭环）。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine
from neurova.memory import distiller
from neurova.memory.pending_memory import PendingMemoryStore


def _row(db_path: str, memory_id: str) -> sqlite3.Row:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
    conn.close()
    assert row is not None
    return row


class _StubLlm:
    def __init__(self, payload: str):
        self._payload = payload
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append(list(messages))
        return SimpleNamespace(content=self._payload)


def _makeIsolatedManager(tmp_path, agent_id: str = "hs10-agent") -> MemoryManager:
    return MemoryManager(
        db_path=str(tmp_path / "memories.db"),
        agent_id=agent_id,
        neuser_id="tenant-a",
        user_id="alice",
        enable_buffer=False,
    )


# ── 1. 确定性事件时间抽取单源 ────────────────────────────────────────


def test_extractEventTimeFromTextAbsoluteAndRelativeDates():
    from neurova.memory.event_time import (
        EVENT_TIME_HIGH_CONFIDENCE,
        extractEventTimeFromText,
    )

    ref = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)

    absRes = extractEventTimeFromText("2026年11月20日14:30 架构评审会决定采用双时间戳", referenceTime=ref)
    assert absRes["applied"] is True
    assert absRes["confidence"] >= EVENT_TIME_HIGH_CONFIDENCE
    assert absRes["occurredAt"].startswith("2026-11-20T14:30:00")
    assert absRes["start"].startswith("2026-11-20T14:30:00")

    isoRes = extractEventTimeFromText("2026-11-18 完成了数据库迁移", referenceTime=ref)
    assert isoRes["applied"] is True
    assert isoRes["occurredAt"].startswith("2026-11-18T00:00:00")

    relRes = extractEventTimeFromText("昨天把发布窗口定在周五", referenceTime=ref)
    assert relRes["applied"] is True
    assert relRes["confidence"] >= EVENT_TIME_HIGH_CONFIDENCE
    assert relRes["occurredAt"].startswith("2026-12-19T00:00:00")
    assert relRes["start"].startswith("2026-12-19T00:00:00")
    assert relRes["end"].startswith("2026-12-19T23:59:59")


def test_extractEventTimeRejectsVagueAndNegativeSamples():
    from neurova.memory.event_time import (
        EVENT_TIME_HIGH_CONFIDENCE,
        extractEventTimeFromText,
    )

    ref = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)

    # 无日期
    noDate = extractEventTimeFromText("林峰偏好深色主题写代码", referenceTime=ref)
    assert noDate["applied"] is False
    assert noDate["occurredAt"] is None
    assert noDate["confidence"] == 0.0

    # 模糊时间词：低置信，绝不落 occurred_at
    for text in (
        "最近打算去上海出差，具体时间还没定",
        "前几天聊过这个方案",
        "改天再约吃饭",
        "大概2026-11-20左右吧",
        "Recently discussed dark theme",
    ):
        vague = extractEventTimeFromText(text, referenceTime=ref)
        assert vague["applied"] is False, (text, vague)
        assert vague["occurredAt"] is None
        assert vague["confidence"] < EVENT_TIME_HIGH_CONFIDENCE

    # 负例：人名/乐队含月份、版本号、非法日期，绝不误抽
    for neg in (
        "五月天乐队演唱会很精彩",
        "升级到版本 v2026.11.20 后正常",
        "会议定在 2026-02-30 举行",
    ):
        res = extractEventTimeFromText(neg, referenceTime=ref)
        assert res["applied"] is False, (neg, res)
        assert res["occurredAt"] is None


# ── 2. 主写链路事件时间落库与不覆盖 mentioned_at ────────────────────────


def test_primaryWriteExtractsOccurredAtWithoutOverwritingMentionedAt(tmp_path):
    manager = _makeIsolatedManager(tmp_path)
    mentioned = datetime(2026, 12, 20, 9, 0, 0, tzinfo=timezone.utc)

    memId = manager.remember(
        content="2026年11月20日架构评审会决定上线双时间戳",
        memory_type="episodic",
        mentioned_at=mentioned,
    )
    row = _row(manager._persist_db_path, memId)
    occurred = datetime.fromisoformat(row["occurred_at"])
    storedMentioned = datetime.fromisoformat(row["mentioned_at"])

    assert occurred == datetime(2026, 11, 20, 0, 0, 0, tzinfo=timezone.utc)
    # 绝不覆盖既有 mentioned_at
    assert storedMentioned == mentioned
    assert occurred != storedMentioned

    mem = manager.get_memory(memId)
    meta = mem["metadata"]
    assert meta["eventTimeConfidence"] >= 0.7
    assert meta["eventTime"]["applied"] is True
    assert meta["eventTime"]["occurredAt"].startswith("2026-11-20")


def test_primaryWriteNoDateKeepsMentionedAt(tmp_path):
    manager = _makeIsolatedManager(tmp_path)
    mentioned = datetime(2026, 12, 20, 9, 15, 0, tzinfo=timezone.utc)

    memId = manager.remember(
        content="用户偏好简洁的中文回复风格",
        memory_type="semantic",
        mentioned_at=mentioned,
    )
    row = _row(manager._persist_db_path, memId)
    assert datetime.fromisoformat(row["mentioned_at"]) == mentioned
    assert datetime.fromisoformat(row["occurred_at"]) == mentioned
    mem = manager.get_memory(memId)
    assert "eventTimeConfidence" not in (mem["metadata"] or {})


def test_primaryWriteVagueDateFallsBackToMentionedAtWithLowConfidence(tmp_path):
    manager = _makeIsolatedManager(tmp_path)
    mentioned = datetime(2026, 12, 20, 9, 30, 0, tzinfo=timezone.utc)

    memId = manager.remember(
        content="最近打算去上海出差，时间待定",
        memory_type="episodic",
        mentioned_at=mentioned,
    )
    row = _row(manager._persist_db_path, memId)
    assert datetime.fromisoformat(row["mentioned_at"]) == mentioned
    assert datetime.fromisoformat(row["occurred_at"]) == mentioned
    meta = manager.get_memory(memId)["metadata"]
    assert meta["eventTimeConfidence"] < 0.7
    assert meta["eventTime"]["applied"] is False


def test_primaryWriteExplicitOccurredAtAndDisableSwitch(tmp_path, monkeypatch):
    manager = _makeIsolatedManager(tmp_path)
    mentioned = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
    explicit = datetime(2026, 10, 5, 8, 0, 0, tzinfo=timezone.utc)

    # 显式 occurred_at 优先，不被正文覆盖
    memId = manager.remember(
        content="2026年11月20日复核记录",
        memory_type="episodic",
        occurred_at=explicit,
        mentioned_at=mentioned,
    )
    row = _row(manager._persist_db_path, memId)
    assert datetime.fromisoformat(row["occurred_at"]) == explicit
    assert datetime.fromisoformat(row["mentioned_at"]) == mentioned

    # 关闭开关回退旧行为：不抽正文事件时间
    monkeypatch.setenv("NEUROVA_MEMORY_EVENT_TIME_EXTRACT", "off")
    fallbackId = manager.remember(
        content="2026年11月20日开关关闭测试",
        memory_type="episodic",
        mentioned_at=mentioned,
    )
    rowOff = _row(manager._persist_db_path, fallbackId)
    assert datetime.fromisoformat(rowOff["occurred_at"]) == mentioned
    assert datetime.fromisoformat(rowOff["mentioned_at"]) == mentioned


def test_primaryWriteOccurredAtFeedsTemporalRecallChannel(tmp_path):
    """写入→落库→T2 temporal 通道按事件时间窗消费闭环。"""
    manager = _makeIsolatedManager(tmp_path)
    mentioned = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
    with manager.request_scope(neuser_id="tenant-a", user_id="alice"):
        targetId = manager.remember(
            content="2026年11月20日发布双时间戳方案",
            memory_type="episodic",
            mentioned_at=mentioned,
        )
        otherId = manager.remember(
            content="2026年09月01日初始化仓库环境",
            memory_type="episodic",
            mentioned_at=mentioned,
        )
        assert targetId and otherId

        engine = NeurovaRecallEngine(memory_manager=manager)
        window = (
            datetime(2026, 11, 15, 0, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 11, 25, 23, 59, 59, tzinfo=timezone.utc),
        )
        result = engine.recall("双时间戳方案", limit=5, time_window=window)
        temporalIds = [
            item.memory_id
            for item in result.recalled_memories
            if "temporal" in (item.metadata.get("channel_scores") or {})
        ]
        assert targetId in temporalIds
        assert otherId not in temporalIds


# ── 3. 蒸馏六维质量校验与结构化 eventTime ────────────────────────────


def test_distillQualityDropsLowValueAndLanguageMismatch(tmp_path, monkeypatch):
    """必然性/选择性/原语言/极低置信不满足时直接丢弃，不静默进 pending。"""
    store = PendingMemoryStore(str(tmp_path / "pending-drop.db"))
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "full")
    distiller.resetDistillerBreaker("hs10-drop")

    payload = json.dumps([
        # 必然性不通过：纯寒暄
        {"content": "好的收到", "category": "fact", "speaker": "user", "confidence": 0.9},
        # 选择性不通过：无信息元话语
        {"content": "用户发了一条消息", "category": "fact", "speaker": "user", "confidence": 0.9},
        # 原语言不通过：中文对话翻成英文
        {"content": "Lin Feng prefers dark theme when coding", "category": "preference", "speaker": "user", "confidence": 0.9},
        # 置信度过低 (<0.4)：丢弃
        {"content": "林峰也许可能大概会考虑换数据库", "category": "project", "speaker": "user", "confidence": 0.2},
        # 合法高质量候选：保留
        {"content": "林峰写代码偏好深色主题", "category": "preference", "speaker": "user", "confidence": 0.92},
    ], ensure_ascii=False)

    agent = SimpleNamespace(config=SimpleNamespace(agent_id="hs10-drop"), llm_client=_StubLlm(payload))
    try:
        out = asyncio.run(distiller.distillTurnMemory(
            agent,
            user_input="我平时写代码喜欢深色主题，顺便说说最近项目情况，好的收到。",
            reply="好的，已了解您的深色主题偏好。",
            scope=("hs10-drop", "tenant-a", "alice", "direct"),
        ))
        assert out["quality_dropped"] == 4, out
        assert out["submitted"] == 1, out
        rows = store.list_pending(scope=("hs10-drop", "tenant-a", "alice", "direct"))
        assert len(rows) == 1
        assert rows[0]["content"] == "林峰写代码偏好深色主题"
        assert rows[0]["metadata"]["speaker"] == "user"
        assert rows[0]["metadata"]["confidence"] == 0.92
        assert rows[0]["metadata"]["writeQuality"]["disposition"] == "pass"
    finally:
        store.close()


def test_distillQualityDowngradesAttributionAndMidConfidenceToPendingReview(tmp_path, monkeypatch):
    """归属错位（把助手建议归成用户偏好）与中置信(0.4~0.7)降级为 pending_review 并留痕。"""
    store = PendingMemoryStore(str(tmp_path / "pending-review.db"))
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "sparse")
    distiller.resetDistillerBreaker("hs10-review")

    payload = json.dumps([
        {
            "content": "用户偏好采用蓝绿部署",
            "category": "preference",
            "speaker": "assistant",
            "confidence": 0.85,
        },
        {
            "content": "林峰下季度可能扩容集群",
            "category": "project",
            "speaker": "user",
            "confidence": 0.55,
        },
    ], ensure_ascii=False)

    agent = SimpleNamespace(config=SimpleNamespace(agent_id="hs10-review"), llm_client=_StubLlm(payload))
    try:
        out = asyncio.run(distiller.distillTurnMemory(
            agent,
            user_input="部署方式我还在考虑中。",
            reply="我建议你可以考虑蓝绿部署，也听说下季度可能需要扩容集群。",
            scope=("hs10-review", "tenant-a", "alice", "direct"),
        ))
        assert out["quality_downgraded"] == 2, out
        assert out["submitted"] == 2, out
        rows = store.list_pending(scope=("hs10-review", "tenant-a", "alice", "direct"))
        byContent = {row["content"]: row for row in rows}

        attrRec = byContent["用户偏好采用蓝绿部署"]
        assert attrRec["metadata"]["writeQuality"]["disposition"] == "pending_review"
        assert "attribution_mismatch" in attrRec["metadata"]["writeQuality"]["issues"]
        assert attrRec["metadata"]["needsReview"] is True

        midRec = byContent["林峰下季度可能扩容集群"]
        assert midRec["metadata"]["writeQuality"]["disposition"] == "pending_review"
        assert "low_confidence" in midRec["metadata"]["writeQuality"]["issues"]
    finally:
        store.close()


def test_distillEventTimeConfidenceGateAndNoInventionToConfirmedMemory(tmp_path, monkeypatch):
    """蒸馏事件时间：高置信落 occurred_at；低置信/无日期臆造拒写并保留 mentioned_at。"""
    store = PendingMemoryStore(str(tmp_path / "pending-event.db"))
    manager = _makeIsolatedManager(tmp_path, agent_id="hs10-ev")
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "sparse")
    distiller.resetDistillerBreaker("hs10-ev")
    scope = ("hs10-ev", "tenant-a", "alice", "direct")

    # 1) 有明确日期 + 高置信 → 落 event_time + eventTimeConfidence
    llmHigh = _StubLlm(json.dumps([{
        "content": "林峰在2026年11月20日完成了双时间戳评审",
        "category": "project",
        "memory_type": "episodic",
        "speaker": "user",
        "confidence": 0.93,
        "eventTime": {
            "occurredAt": "2026-11-20",
            "start": "2026-11-20",
            "end": "2026-11-20",
            "confidence": 0.95,
        },
    }], ensure_ascii=False))
    agentHigh = SimpleNamespace(
        config=SimpleNamespace(agent_id="hs10-ev"), memory_manager=manager, llm_client=llmHigh,
    )
    try:
        out1 = asyncio.run(distiller.distillTurnMemory(
            agentHigh,
            user_input="我在2026年11月20日完成了双时间戳方案评审。",
            reply="好的，已记录2026年11月20日的评审结论。",
            scope=scope,
        ))
        assert out1["submitted"] == 1 and out1["event_time_applied"] == 1, out1
        rec1 = store.list_pending(scope=scope)[0]
        assert rec1["event_time"].startswith("2026-11-20")
        assert rec1["metadata"]["eventTimeConfidence"] == 0.95
        assert rec1["metadata"]["eventTime"]["applied"] is True

        # confirm 进入主库，occurred_at 落事件日期且不覆盖 mentioned_at
        memId1 = manager.remember(
            content=rec1["content"],
            category=rec1["category"],
            memory_type=rec1["memory_type"],
            metadata=rec1["metadata"],
            occurred_at=rec1["event_time"] or None,
        )
        row1 = _row(manager._persist_db_path, memId1)
        assert datetime.fromisoformat(row1["occurred_at"]).date().isoformat() == "2026-11-20"
        assert datetime.fromisoformat(row1["mentioned_at"]).date().isoformat() != "2026-11-20"
        assert manager.get_memory(memId1)["metadata"]["eventTimeConfidence"] == 0.95

        # 2) 低置信事件时间 (<0.7) → 不写 event_time，confirm 后退化 mentioned_at
        llmLow = _StubLlm(json.dumps([{
            "content": "林峰在2026年10月15日左右做过压测",
            "category": "project",
            "memory_type": "episodic",
            "speaker": "user",
            "confidence": 0.85,
            "eventTime": {
                "occurredAt": "2026-10-15",
                "confidence": 0.45,
            },
        }], ensure_ascii=False))
        agentLow = SimpleNamespace(
            config=SimpleNamespace(agent_id="hs10-ev"), memory_manager=manager, llm_client=llmLow,
        )
        out2 = asyncio.run(distiller.distillTurnMemory(
            agentLow,
            user_input="2026年10月15日左右做过一次压测。",
            reply="已记录。",
            scope=scope,
        ))
        assert out2["submitted"] == 1 and out2["event_time_rejected"] == 1, out2
        rec2 = [r for r in store.list_pending(scope=scope) if "压测" in r["content"]][0]
        assert rec2["event_time"] == ""
        assert rec2["metadata"]["eventTimeConfidence"] == 0.45
        assert rec2["metadata"]["eventTime"]["applied"] is False

        # 3) 无日期对话但 LLM 臆造日期 → 防臆造拦截，不写 event_time，降置信并标 ungrounded_date
        llmInvent = _StubLlm(json.dumps([{
            "content": "林峰偏好使用机械键盘写代码",
            "category": "preference",
            "memory_type": "semantic",
            "speaker": "user",
            "confidence": 0.9,
            "eventTime": {
                "occurredAt": "2026-12-20",
                "confidence": 0.92,
            },
        }], ensure_ascii=False))
        agentInvent = SimpleNamespace(
            config=SimpleNamespace(agent_id="hs10-ev"), memory_manager=manager, llm_client=llmInvent,
        )
        out3 = asyncio.run(distiller.distillTurnMemory(
            agentInvent,
            user_input="我平时写代码一直偏好使用机械键盘。",
            reply="好的，记住了您的键盘偏好。",
            scope=scope,
        ))
        assert out3["submitted"] == 1 and out3["event_time_rejected"] == 1, out3
        rec3 = [r for r in store.list_pending(scope=scope) if "机械键盘" in r["content"]][0]
        assert rec3["event_time"] == ""
        assert rec3["metadata"]["eventTimeConfidence"] < 0.7
        assert rec3["metadata"]["eventTime"]["reason"] == "ungrounded_date"
        assert "ungrounded_date" in rec3["metadata"]["writeQuality"]["issues"]
    finally:
        store.close()


# ── 4. HTTP 主写端点 POST /api/v1/memory 透传事件时间 ──────────────────


def test_httpAddMemoryExtractsAndExposesOccurredAt(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_JWT_SECRET_KEY", "hs10_http_test_secret_key_0123456789")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api import auth as memory_auth
    from neurova.api.endpoints.memory.base import router as memory_router
    from neurova.api.error_handlers import register_error_handlers
    from tests.auth_headers import bearerHeaders

    manager = _makeIsolatedManager(tmp_path, agent_id="default")
    monkeypatch.setattr("neurova.api.endpoints.memory.base.get_memory_manager", lambda *a, **k: manager)
    monkeypatch.setattr("neurova.api.endpoints.memory.crud.get_memory_manager", lambda *a, **k: manager)

    app = FastAPI()
    app.include_router(memory_router, prefix="/api/v1/memory")
    register_error_handlers(app)
    app.dependency_overrides[memory_auth.get_current_user_or_default] = lambda: {
        "user_id": "alice", "username": "alice", "role": "user", "neuser_id": "tenant-a",
    }

    client = TestClient(app, headers=bearerHeaders("alice"))
    mentioned = "2026-12-20T10:00:00+00:00"
    resp = client.post("/api/v1/memory", json={
        "content": "2026年11月20日发布了新版本",
        "memory_type": "episodic",
        "mentioned_at": mentioned,
    })
    assert resp.status_code == 200, resp.text
    memId = resp.json()["data"]["memory_id"]

    row = _row(manager._persist_db_path, memId)
    assert datetime.fromisoformat(row["occurred_at"]) == datetime(2026, 11, 20, 0, 0, 0, tzinfo=timezone.utc)
    assert datetime.fromisoformat(row["mentioned_at"]) == datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)

    got = client.get(f"/api/v1/memory/{memId}")
    assert got.status_code == 200, got.text
    payload = got.json()["data"]
    assert str(payload["occurred_at"]).startswith("2026-11-20")
    assert str(payload["mentioned_at"]).startswith("2026-12-20")

    # 低置信结构化 event_time 经 HTTP 主写不写 occurred_at，退化为 mentioned_at
    lowResp = client.post("/api/v1/memory", json={
        "content": "林峰偏好深色主题",
        "memory_type": "semantic",
        "mentioned_at": mentioned,
        "event_time": {"occurredAt": "2026-11-20", "confidence": 0.4},
    })
    assert lowResp.status_code == 200, lowResp.text
    lowId = lowResp.json()["data"]["memory_id"]
    lowRow = _row(manager._persist_db_path, lowId)
    assert datetime.fromisoformat(lowRow["occurred_at"]) == datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
    assert manager.get_memory(lowId)["metadata"]["eventTimeConfidence"] == 0.4

    # 非法 ISO 时间显式 422（不静默吞错）
    badResp = client.post("/api/v1/memory", json={
        "content": "非法时间测试",
        "occurred_at": "not-a-date",
    })
    assert badResp.status_code == 422, badResp.text
