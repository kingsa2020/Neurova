# -*- coding: utf-8 -*-
"""HS-06 常驻答案结构化正文、delta 增量刷新、历史与反撤回改写（升级计划 波 1）。

钉住的契约：
- 写入面：``standing_answers`` 增 ``structured_body``（sections/blocks：稳定
  ``blockId``、text、sourceIds、updatedAt、retracted）与 ``answer_version``；
  每次写入落 ``standing_answer_versions`` 历史（≤50 环，最新在前）；旧纯文本行
  （structured_body 空）读面虚拟构建结构化视图兼容；
- 刷新面：证据（based_on/evidence ids）未变化 → 零 LLM、零写入、整行逐字节不变；
  证据变化 → 确定性基线/合成（失败回退基线）并按 delta ops 更新块，块 id 稳定；
- 反撤回改写：被引用记忆失效 → 对应块改写为显式「引用已失效」说明（原答案保留）
  并标 retracted，写回主表且版本递增；``_retractionSuffix`` 保留为纯文本回退；
- 历史读面：``getStandingAnswerHistory`` 按作用域读版本快照。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)

NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _reset_standing_gates():
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    sa.setStandingGate(None)
    sa.setSynthesisGate(None)
    yield
    sa.setStandingGate(None)
    sa.setSynthesisGate(None)


def _mgr(tmp_path, agent_id="c3", name="c3.db"):
    return MemoryManager(db_path=str(tmp_path / name), agent_id=agent_id, enable_buffer=False)


def _rowRaw(manager, questionSig):
    conn = sqlite3.connect(str(manager._persist_db_path))
    try:
        return conn.execute(
            "SELECT * FROM standing_answers WHERE question_signature = ?",
            (questionSig,),
        ).fetchone()
    finally:
        conn.close()


def test_upsertWritesStructuredBodyAndVersionHistory(tmp_path):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    src1 = m.remember("报销审批需要直属上级与财务双签", memory_type="episodic")
    src2 = m.remember("报销审批需在周五前提交", memory_type="episodic")
    assert sa.upsertStandingAnswer(
        m, "报销审批流程", "直属上级与财务双签", [src1], now=NOW,
    )
    hit = sa.lookupStandingAnswer(m, "报销审批流程")
    assert hit is not None
    assert hit["answer_version"] == 1
    body = hit["structured_body"]
    blocks = body["sections"][0]["blocks"]
    assert len(blocks) == 1
    assert blocks[0]["blockId"] == sa.standingBlockId("报销审批流程")
    assert blocks[0]["text"] == "直属上级与财务双签"
    assert blocks[0]["sourceIds"] == [src1]
    assert blocks[0]["updatedAt"] == NOW.isoformat()

    assert sa.upsertStandingAnswer(
        m, "报销审批流程", "直属上级与财务双签；周五前提交", [src1, src2], now=LATER,
    )
    hit2 = sa.lookupStandingAnswer(m, "报销审批流程")
    assert hit2["answer_version"] == 2
    block2 = hit2["structured_body"]["sections"][0]["blocks"][0]
    assert block2["blockId"] == blocks[0]["blockId"], "块 id 必须稳定"
    assert block2["sourceIds"] == [src1, src2]
    assert block2["updatedAt"] == LATER.isoformat()

    history = sa.getStandingAnswerHistory(m, "报销审批流程")
    assert [h["version"] for h in history] == [2, 1], "历史最新在前"
    assert history[0]["answer"] == "直属上级与财务双签；周五前提交"
    assert history[1]["answer"] == "直属上级与财务双签"


def test_unchangedRefreshZeroLlmAndByteIdentical(tmp_path):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    m.remember("用户偏好使用高对比度主题", memory_type="episodic")
    written1 = sa.refreshStandingAnswers(m, now=NOW)
    assert written1
    hit = sa.lookupStandingAnswer(m, written1[0])
    assert hit is not None
    sig = sa.questionSignature(hit["question"])
    rawBefore = _rowRaw(m, sig)
    assert rawBefore is not None

    sa.setSynthesisGate(True)

    def _mustNotCall(prompt):
        raise AssertionError("无变化刷新不得调用 LLM")

    try:
        written2 = sa.refreshStandingAnswers(m, now=LATER, llmFn=_mustNotCall)
    finally:
        sa.setSynthesisGate(False)
    assert written2 == [], f"无变化刷新不应写入: {written2}"
    assert _rowRaw(m, sig) == rawBefore, "无变化刷新必须保持整行逐字段不变"


def test_changedEvidenceDeltaSynthesisKeepsBlockId(tmp_path):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    first = m.remember("用户偏好使用高对比度主题", memory_type="episodic")
    written = sa.refreshStandingAnswers(m, now=NOW)
    assert written
    hit1 = sa.lookupStandingAnswer(m, written[0])
    blockId = hit1["structured_body"]["sections"][0]["blocks"][0]["blockId"]

    second = m.remember("用户偏好使用高对比度主题并开启大字模式", memory_type="episodic")
    calls = {"n": 0}

    def _llm(prompt):
        calls["n"] += 1
        return json.dumps({
            "answer": "用户偏好高对比度主题与大字模式。",
            "used_ids": [first, second],
        }, ensure_ascii=False)

    sa.setSynthesisGate(True)
    try:
        written2 = sa.refreshStandingAnswers(m, now=LATER, llmFn=_llm)
    finally:
        sa.setSynthesisGate(False)
    assert calls["n"] == 1, "证据变化且合成门开时才调 LLM"
    assert written2 == [written[0]]
    hit2 = sa.lookupStandingAnswer(m, written[0])
    assert hit2["answer"] == "用户偏好高对比度主题与大字模式。"
    assert hit2["structured_body"]["sections"][0]["blocks"][0]["blockId"] == blockId
    assert hit2["answer_version"] == 2
    assert hit2["structured_body"].get("lastDelta"), "delta ops 应记录在结构化正文"


def test_retractionRewriteUpdatesBlockAndPersists(tmp_path):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    src = m.remember("报销旧口径需要纸质单", memory_type="episodic")
    written = sa.refreshStandingAnswers(m, now=NOW)
    assert written
    question = written[0]
    hit1 = sa.lookupStandingAnswer(m, question)
    versionBefore = hit1["answer_version"]

    m.forget(src)
    sa.setStandingGate(True)
    try:
        rows = sa.standingAnswerMemories(m, question)
        hit2 = sa.lookupStandingAnswer(m, question)
    finally:
        sa.setStandingGate(False)
    text = rows[0]["content"]
    assert "引用已失效" in text and "报销旧口径" in text

    block = hit2["structured_body"]["sections"][0]["blocks"][0]
    assert block.get("retracted") is True
    assert "引用已失效" in block["text"] and "报销旧口径" in block["text"]
    assert hit2["answer_version"] == versionBefore + 1
    history = sa.getStandingAnswerHistory(m, question)
    assert len(history) >= 2 and history[0]["version"] == versionBefore + 1
    # 纯文本回退仍可用（旧契约保留）
    assert "引用已失效" in sa._retractionSuffix([{"id": src, "reason": "forgotten"}])


def test_legacyPlaintextRowStillReadable(tmp_path):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    src = m.remember("用户偏好使用暗色主题", memory_type="episodic")
    assert sa.upsertStandingAnswer(m, "偏好主题", "暗色主题", [src], now=NOW)
    conn = sqlite3.connect(str(m._persist_db_path))
    try:
        conn.execute(
            "UPDATE standing_answers SET structured_body = '', answer_version = 1",
        )
        conn.commit()
    finally:
        conn.close()
    hit = sa.lookupStandingAnswer(m, "偏好主题")
    assert hit is not None
    block = hit["structured_body"]["sections"][0]["blocks"][0]
    assert block["text"] == "暗色主题"
    assert block["blockId"] == sa.standingBlockId("偏好主题")
    assert block["sourceIds"] == [src]
