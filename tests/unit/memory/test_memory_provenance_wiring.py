"""记忆溯源接线：写入落溯源行、改写留原文、世代链可读（2026-12-15）。

背景：`memory_provenance` 此前只有 DDL（`scripts/legacy/memory_seed/init_db.py:174`），
全仓零写入零读取——`schema` 看起来有溯源能力，实际回答不了"这条记忆从哪来、
改写过什么"。本测试钉住四件事：

1. `remember` 新写入落一条溯源行（origin/作用域/created_by），普通写入
   `original_content=NULL`（不拿存储换一个读不出来的字段）；
2. 正文改写（`update_memory(content=...)`）落一条 `content_update` 行，
   且 `original_content` = 改写前正文；
3. `memoryLineage` 的每个节点挂最近若干条溯源记录（唯一谱系读口的消费面）；
4. 跨作用域同 id 的溯源行**不回流**（`creation_context` 三键 fail-closed）。
"""

import json
import os
import shutil
import tempfile
import types

import pytest

from neurova.cognitive_layers.memory_layer.lineage import memoryLineage
from neurova.cognitive_layers.memory_layer.manager import MemoryManager


@pytest.fixture()
def mgr():
    tmpdir = tempfile.mkdtemp()
    try:
        yield MemoryManager(
            db_path=os.path.join(tmpdir, "provenance_test.db"),
            agent_id="agent_prov",
            user_id="user_prov",
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _remember(mgr, content, **kwargs):
    kwargs.setdefault("auto_analyze_emotion", False)
    kwargs.setdefault("auto_classify", False)
    kwargs.setdefault("emotion", "neutral")
    return mgr.remember(content, **kwargs)


def test_remember_writes_provenance_row(mgr):
    mem_id = _remember(mgr, "用户的项目代号是启明")

    row = mgr.get_memory(mem_id)
    assert row is not None
    records = mgr.provenanceRecordsFor(row)
    assert len(records) == 1, "新写入应落一条溯源行"
    record = records[0]
    assert record["origin"] == "agent"
    assert record["transformations"] is None
    assert record["original_content"] is None, "普通写入不存原文（口径：仅改写类）"
    assert record["created_by"] == "user_prov"


def test_content_update_records_original(mgr):
    mem_id = _remember(mgr, "旧结论：仓库地址在深圳")

    assert mgr.update_memory(mem_id, content="新结论：仓库地址已迁东莞") is True

    records = mgr.provenanceRecordsFor(mgr.get_memory(mem_id))
    updates = [r for r in records if r["transformations"] == "content_update"]
    assert len(updates) == 1, f"应有一条 content_update，实得 {records}"
    assert updates[0]["original_content"] == "旧结论：仓库地址在深圳"


def test_lineage_nodes_carry_provenance(mgr):
    mem_id = _remember(mgr, "第一版说法")
    assert mgr.update_memory(mem_id, content="第二版说法") is True

    result = memoryLineage(mgr, mem_id)
    assert result is not None
    node = next(n for n in result["nodes"] if n["id"] == mem_id)
    prov = node.get("provenance")
    assert prov, "世代链节点应带溯源记录"
    assert any(p["transformations"] == "content_update" for p in prov)


def test_cross_scope_provenance_does_not_leak(mgr):
    mem_id = _remember(mgr, "本作用域的事实")
    row = mgr.get_memory(mem_id)

    # 伪造另一作用域的同 id 溯源行（模拟跨作用域 id 重号）
    mgr._recordProvenance(
        types.SimpleNamespace(
            id=mem_id,
            agent_id="other_agent",
            neuser_id="other_neuser",
            user_id="other_user",
            origin="agent",
        )
    )

    records = mgr.provenanceRecordsFor(row)
    for record in records:
        ctx = json.loads(record.get("creation_context") or "{}")
        assert (ctx.get("agent_id"), ctx.get("neuser_id"), ctx.get("user_id")) == (
            "agent_prov",
            "default",
            "user_prov",
        ), "跨作用域溯源行不得回流"
