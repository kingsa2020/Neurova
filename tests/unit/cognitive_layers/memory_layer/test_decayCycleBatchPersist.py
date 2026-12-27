# -*- coding: utf-8 -*-
"""记忆温度衰减周期必须走单事务批量持久化。

`run_decay_cycle` 逐条调 `_persist_memory`（每条一次 commit/fsync），500 条记忆
实测耗时 11-14s——它在 post-chat 响应路径上 await，直接把 SSE `done` 拖后。
`persist_memory_batch` 已存在（单事务 executemany/多行 upsert），衰减应使用它。
"""

import threading
from datetime import datetime, timedelta, timezone

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.models import (
    EmotionType,
    LifecycleStage,
    Memory,
    MemoryCategory,
    MemoryType,
)


def _mem(mid: str, temperature: float = 60.0) -> Memory:
    mem = Memory(
        id=mid,
        content=f"content-{mid}",
        memory_type=MemoryType.SEMANTIC,
        category=MemoryCategory.GENERAL,
        lifecycle_stage=LifecycleStage.ACTIVE,
        emotion=EmotionType.NEUTRAL,
        temperature=temperature,
        agent_id="a1",
        neuser_id="n1",
        user_id="u1",
    )
    mem.last_accessed_at = datetime.now(timezone.utc) - timedelta(days=3)
    return mem


def test_decayCycle_persistsViaSingleBatch(tmp_path):
    mgr = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="a1", neuser_id="n1", user_id="u1")
    for i in range(5):
        mem = _mem(f"m{i}")
        mgr._memories[mem.id] = mem

    batchSizes = []
    singleCalls = []
    origBatch = mgr.persist_memory_batch
    origSingle = mgr._persist_memory

    def _spyBatch(mems):
        batchSizes.append(len(mems))
        return origBatch(mems)

    def _spySingle(mem):
        singleCalls.append(mem.id)
        return origSingle(mem)

    mgr.persist_memory_batch = _spyBatch
    mgr._persist_memory = _spySingle

    count = mgr.run_decay_cycle(max_memories=100)

    assert count >= 5, f"衰减应处理全部 5 条，实际 {count}"
    assert singleCalls == [], f"_persist_memory 逐条 commit 未收口（{len(singleCalls)} 次）"
    assert len(batchSizes) == 1 and batchSizes[0] >= 5, f"应单次批量落盘，实际 {batchSizes}"
