# -*- coding: utf-8 -*-
"""记忆召回排序确定性（E1 前置根修）。

问题：温度 Top-N 等同值键 + LIMIT 截断的 SQL 无次级 tie-break 键，同温行
的选择与顺序依赖 SQLite 扫描路径；融合打分同分群内顺序继承该不确定性，
memory_id 为随机 uuid 时跨播种读数漂移（D7 探针实测同基准两次播种
MRR 0.5917 vs 0.6333——分数变化可能来自 uuid 运气而非检索代码改动）。

判据：固定 id 播种（同一批内容/温度，两次独立建库）后，生产召回的
行选择与顺序必须逐位一致。SQL 是行序唯一事实源，补 `id ASC` 次级键
（单库内 id 恒定→同温截断行选择固定；跨播种由评测 fixture 固定 id 闭环）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)

# 30 条同温度行（内容互异、无词面混淆），limit=10 走截断路径
_SAME_TEMP_CONTENTS = [
    f"例行巡检条目 {i:02d}：机房机柜 {i:02d} 号温湿度正常，例行记录编号 RX{i:02d}"
    for i in range(30)
]


def _seed_with_fixed_ids(db_path: str, contents: list[str], temperature: float = 55.0):
    """播种同温度行并固定 id（评测装置：排除 id 随机性）。

    remember 原生接受 id 参数（manager_ingest.py:391 kwargs.get("id")），
    直接固定业务 id（mem_ 前缀默认计数序在跨库播种下同为序号但依依赖
    计数器初值，显式固定更稳）。
    """
    manager = MemoryManager(db_path=db_path, agent_id="orderprobe", enable_buffer=False)
    now = datetime.now(timezone.utc)
    ids: list[str] = []
    for i, content in enumerate(contents):
        fixed = f"fixed-{i:03d}"
        returned = manager.remember(
            content=content,
            memory_type="episodic",
            id=fixed,
            metadata={"chat_scope": "direct"},
        )
        ids.append(returned)
    # 受控温度与时间戳（排除温度/时间随机性）
    conn = sqlite3.connect(str(manager._persist_db_path))
    conn.execute(
        "UPDATE memories SET temperature = ?, last_accessed_at = ?, created_at = ?",
        (
            temperature,
            (now - timedelta(days=1)).isoformat(),
            (now - timedelta(days=2)).isoformat(),
        ),
    )
    conn.commit()
    conn.close()
    manager._load_from_db()
    return manager, ids


def test_temperatureTopNCutStableAcrossFixedIdSeeds(tmp_path):
    """同温 LIMIT 截断：两个固定 id 独立库，Top-N 行选择与顺序逐位一致。"""
    manager_a, ids_a = _seed_with_fixed_ids(str(tmp_path / "order_a.db"), _SAME_TEMP_CONTENTS)
    manager_b, ids_b = _seed_with_fixed_ids(str(tmp_path / "order_b.db"), _SAME_TEMP_CONTENTS)
    assert ids_a == ids_b  # 播种装置自身确定性

    top_a = [row["content"] for row in manager_a.get_top_memories_by_temperature(limit=10)]
    top_b = [row["content"] for row in manager_b.get_top_memories_by_temperature(limit=10)]
    assert len(top_a) == 10
    assert top_a == top_b, (
        "同温 LIMIT 截断跨库不稳定（SQLite 无次级键时行选择未定义）：\n"
        f"A={top_a}\nB={top_b}"
    )


def test_fusionRecallStableAcrossFixedIdSeeds(tmp_path):
    """融合召回：两个固定 id 独立库，同查询集 recalled 序列逐位一致。"""
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    contents = _SAME_TEMP_CONTENTS[:20]
    manager_a, _ = _seed_with_fixed_ids(str(tmp_path / "fusion_a.db"), contents)
    manager_b, _ = _seed_with_fixed_ids(str(tmp_path / "fusion_b.db"), contents)
    engine_a = NeurovaRecallEngine(memory_manager=manager_a, use_plugins=False)
    engine_b = NeurovaRecallEngine(memory_manager=manager_b, use_plugins=False)

    probe = contents[3]  # 词面直查，目标必高相关
    seq_a = [m.memory_id for m in engine_a.recall(probe, limit=10).recalled_memories]
    seq_b = [m.memory_id for m in engine_b.recall(probe, limit=10).recalled_memories]
    assert seq_a == seq_b, (
        f"同分群顺序跨库漂移：\nA={seq_a}\nB={seq_b}"
    )
