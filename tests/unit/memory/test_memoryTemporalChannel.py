# -*- coding: utf-8 -*-
"""T2：temporal 时间窗通道（第七通道，超越计划批次二）。

问题：查询带时间语义时（「上周说过的 X」）本仓只能靠 embedding 碰——
T1 双时间戳落地后，temporal 通道按 occurred_at 窗过滤召回。与 C6
isVisibleAt 正交（有效期=现在可见性，时间窗=历史问答）；窗口分桶
spread 防近因淹没（大窗口各桶取最强，不只回近因）。

隔离：时间窗过滤是三元组作用域内的行级谓词（先过 isolation 与作用域
过滤，再套时间窗）——谓词单点在 Memory.occurredWithin，插件面与传统
路径共用，不在检索面各写一份时间判断。

评测（卡验收）：temporal 类 case ≥4——「窗口内记忆命中、窗口外不命中」。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

pytestmark = pytest.mark.timeout(300)

NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)


def _seed(tmp_path):
    """播种带显式事件时间的语料（四段分布：上周/上月/去年/无事件时间）。"""
    manager = MemoryManager(db_path=str(tmp_path / "t2.db"), agent_id="t2", enable_buffer=False)
    manager._hit_writeback = False
    specs = [
        ("上周的部署评审决定用蓝绿发布", NOW - timedelta(days=5)),
        ("上周三的数据迁移脚本已完成", NOW - timedelta(days=4)),
        ("上月的季度复盘定了三个 OKR", NOW - timedelta(days=32)),
        ("去年的年会地点在合肥", NOW - timedelta(days=380)),
        ("生产环境的数据库时区是 UTC", None),  # 无事件时间
    ]
    for content, occurred in specs:
        manager.remember(
            content=content,
            memory_type="episodic",
            occurred_at=occurred,
        )
    manager._load_from_db()
    engine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False)
    return manager, engine


def test_temporalChannelHitWithinWindow(tmp_path):
    """窗口内记忆：recall(time_window=...) 命中窗口内事件。"""
    manager, engine = _seed(tmp_path)
    window = (NOW - timedelta(days=7), NOW)
    result = engine.recall("部署评审", limit=5, time_window=window)
    ids = [m.memory_id for m in result.recalled_memories]
    contents = [m.content for m in result.recalled_memories]
    assert any("蓝绿发布" in c for c in contents), (
        f"窗口内事件未命中：{contents}"
    )
    assert ids, "temporal 通道返回空"


def test_temporalChannelExcludesOutsideWindow(tmp_path):
    """窗口外记忆不进 temporal 通道结果（去年/上月的行被窗排除）。

    判据打在 temporal 通道本体（窗口过滤是通道语义）；整体融合召回里
    其他通道按文本命中窗外行是融合层的正常行为，不是窗口过滤的失守。
    """
    manager, engine = _seed(tmp_path)
    window = (NOW - timedelta(days=7), NOW)
    rows = engine._channel_temporal("年会地点", 5, window)
    contents = [m.content for m in rows]
    assert not any("年会" in c for c in contents), (
        f"窗口外事件泄漏进 temporal 通道：{contents}"
    )
    # 上周窗内查询也不该捞到去年的行
    rows = engine._channel_temporal("数据迁移", 5, window)
    contents = [m.content for m in rows]
    assert not any("年会" in c for c in contents), (
        f"去年行泄漏进上周窗：{contents}"
    )


def test_windowSpreadAcrossBuckets(tmp_path):
    """大窗口分桶 spread：远窗事件不被近窗事件淹没。"""
    manager, engine = _seed(tmp_path)
    # 一年窗口：上周的行与去年的行都应出现（各桶取最强，防近因独占）
    window = (NOW - timedelta(days=400), NOW)
    result = engine.recall("数据", limit=8, time_window=window)
    contents = [m.content for m in result.recalled_memories]
    assert any("迁移脚本" in c for c in contents), f"近窗行缺失：{contents}"
    assert any("年会" in c for c in contents), (
        f"大窗口远桶被近因淹没：{contents}"
    )


def test_visibleAtOrthogonalToTimeWindow(tmp_path):
    """与 C6 正交：窗口内但有效期外（valid_until 已过）的行不进 temporal 通道。"""
    manager, engine = _seed(tmp_path)
    manager.remember(
        content="窗口内但已过期的临时通知",
        memory_type="episodic",
        occurred_at=NOW - timedelta(days=2),
        valid_until=NOW - timedelta(days=1),
    )
    manager._load_from_db()
    window = (NOW - timedelta(days=7), NOW)
    rows = engine._channel_temporal("临时通知", 5, window)
    contents = [m.content for m in rows]
    assert not any("已过期" in c for c in contents), (
        f"有效期外的行泄漏进 temporal 通道：{contents}"
    )


def test_noWindowFallsBackToUsualBehavior(tmp_path):
    """无时间窗时行为不变（fail-open：解析失败/不带窗退化现有路径）。"""
    manager, engine = _seed(tmp_path)
    result = engine.recall("部署评审", limit=5)
    contents = [m.content for m in result.recalled_memories]
    assert any("蓝绿发布" in c for c in contents)
