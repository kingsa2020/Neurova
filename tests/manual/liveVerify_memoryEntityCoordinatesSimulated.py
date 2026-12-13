# -*- coding: utf-8 -*-
"""O2 记忆实体坐标模拟观测：外部 ID + 标签漂移 + 跨源同名。

模拟数据只用于观察：临时 `KnowledgeFactStore` + `SourceEntityAdapter`；
证明记忆侧若上游提供稳定 externalId，就能共享 subject_key。当前生产记忆写入
没有 externalId 来源，本脚本不接生产链路。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore  # noqa: E402
from neurova.knowledge.foundation.source_entity_adapter import (  # noqa: E402
    SourceEntityAdapter,
)


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = KnowledgeFactStore(str(Path(tmp) / "memory_coords.db"))
        memory = SourceEntityAdapter(store=store, sourceType="memory")
        crm = SourceEntityAdapter(store=store, sourceType="crm")

        original = memory.resolve("m1", "张三")
        drifted = memory.resolve("m1", "张三丰")
        sameLabelCrossSource = crm.resolve("c1", "张三")
        other = memory.resolve("m2", "李四")

        print(f"memory:m1 张三 -> {original}")
        print(f"memory:m1 张三丰 -> {drifted} (drift_same={original == drifted})")
        print(f"crm:c1 张三 -> {sameLabelCrossSource} (cross_same={original == sameLabelCrossSource})")
        print(f"memory:m2 李四 -> {other} (distinct={original != other})")
        print(f"canonical={store.subjectFor(original)['canonical_label']}")

        assert original == drifted, "同 ID 标签漂移必须沿用原 subject_key"
        assert original == sameLabelCrossSource, "跨源同名应共享坐标"
        assert other != original, "异名异 ID 必须分建"
        assert store.subjectFor(original)["canonical_label"] == "张三"
        print("PASS: O2 记忆实体坐标模拟观测（同 ID 漂移/跨源同名/异名分建）")
        store.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
