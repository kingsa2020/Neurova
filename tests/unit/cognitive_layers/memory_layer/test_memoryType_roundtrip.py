# -*- coding: utf-8 -*-
"""MemoryType 单一事实源往返（审计 2026-12-03 P2-04）。

此前 models.MemoryType（7 值）与 cognitive_storage_engine.MemoryType
（5 值）两份词表并存：models→node 转换时 EMOTIONAL/WORKING/
WORKFLOW_EXPERIENCE 被静默回落成 SEMANTIC（metadata 也不带原值），
node 独有的 TOOL_MEMORY 又不在正文库枚举里。类型精度在转换瞬间丢失，
直接消费节点字段的检索/统计/策略分支无从察觉。

收口为一份：models 取并集（补 TOOL_MEMORY），节点层直接复用同一对象，
未知值仍走显式回落。本文件钉住"节点层不再有第二份枚举"与全成员往返。
"""

from neurova.cognitive_layers.memory_layer import cognitive_storage_engine as cse
from neurova.cognitive_layers.memory_layer import models


def testNodeLayerReusesCanonicalEnum():
    assert cse.MemoryType is models.MemoryType


def testAllCanonicalTypesRoundTripThroughNode():
    for memory_type in models.MemoryType:
        node = cse.UnifiedMemoryNode(content="往返样本", memory_type=memory_type)
        back = cse.UnifiedMemoryNode.from_memory(node.to_memory())
        assert back.memory_type is memory_type, (
            f"{memory_type.name} 经 node 往返后变成 {back.memory_type.name}"
        )


def testToolMemoryIsCanonicalMember():
    assert models.MemoryType.TOOL_MEMORY.value == "tool_memory"
    node = cse.UnifiedMemoryNode(content="x", memory_type=models.MemoryType.TOOL_MEMORY)
    assert node.to_memory().memory_type is models.MemoryType.TOOL_MEMORY
