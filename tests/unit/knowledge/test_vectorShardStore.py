# -*- coding: utf-8 -*-
"""R7 抽核：向量分片生命周期只留一份实现，两份索引只做领域薄壳。"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from neurova.knowledge.vector_shard_io import loadShard, readRevision
from neurova.knowledge.vector_shard_store import VectorShardStore


@pytest.fixture()
def shard(tmp_path):
    return tmp_path / "shard.json"


def test_saveAndLoadRoundTrip(shard, tmp_path):
    store = VectorShardStore(tmp_path, annBackend=None, annResolved=True,
                             annReason="disabled", annMinRecords=10)
    records = {"a": {"vector": [1.0, 0.0], "title": "a", "content": "A"}}
    assert store.save("k", shard, records, "engine-v1") is True
    loaded, engine = loadShard(shard)
    assert loaded == records and engine == "engine-v1"
    count, digest = readRevision(shard)
    assert count >= 0 and digest, "保存后必须留下可读的分片版本"

    other = VectorShardStore(tmp_path, annBackend=None, annResolved=True,
                             annReason="disabled", annMinRecords=10)
    assert other.load("k", shard) == records


def test_loadPicksUpExternalRewriteAndDropsAnn(shard, tmp_path):
    first = VectorShardStore(tmp_path, annBackend=None, annResolved=True,
                             annReason="disabled", annMinRecords=10)
    first.save("k", shard, {"a": {"vector": [1.0], "title": "a"}}, "e1")
    first.load("k", shard)
    first._annIndexes["k"] = object()
    first._annVersions["k"] = first.version("k")

    second = VectorShardStore(tmp_path, annBackend=None, annResolved=True,
                              annReason="disabled", annMinRecords=10)
    second.save("k", shard, {"b": {"vector": [0.0], "title": "b"}}, "e2")
    assert first.load("k", shard) == {"b": {"vector": [0.0], "title": "b"}}
    assert "k" not in first._annIndexes, "盘上版本变了，旧 ANN handle 必须作废"


def test_clearRemovesShardAndRevision(shard, tmp_path):
    store = VectorShardStore(tmp_path, annBackend=None, annResolved=True,
                             annReason="disabled", annMinRecords=10)
    store.save("k", shard, {"a": {"vector": [1.0], "title": "a"}}, "e1")
    store.load("k", shard)
    store.clear("k", shard)
    assert not shard.exists()
    revision = shard.with_suffix(shard.suffix + ".revision")
    assert not revision.exists()
    assert store.load("k", shard) == {}


def test_engineIdentityReadsShardHeader(shard, tmp_path):
    store = VectorShardStore(tmp_path, annBackend=None, annResolved=True,
                             annReason="disabled", annMinRecords=10)
    store.save("k", shard, {"a": {"vector": [1.0], "title": "a"}}, "engine-v9")
    assert store.engineId(shard) == "engine-v9"
    assert store.engineId(tmp_path / "missing.json") == ""


def test_bothIndexesUseTheSameCore():
    from neurova.knowledge.foundation.ontology_vector_index import OntologyVectorIndex
    from neurova.knowledge.vector_index import KnowledgeVectorIndex

    onto = OntologyVectorIndex(":memory:" if False else str(Path.cwd() / ".tmp_ah4r_core"),
                               engine=None, annBackend=None)
    know = KnowledgeVectorIndex(str(Path.cwd() / ".tmp_ah4r_core2"),
                                engine=None, annBackend=None)
    try:
        assert isinstance(onto._shardStore, VectorShardStore)
        assert isinstance(know._shardStore, VectorShardStore)
    finally:
        onto._shardStore = onto._shardStore  # 仅结构断言，不跑索引
        for path in (Path.cwd() / ".tmp_ah4r_core", Path.cwd() / ".tmp_ah4r_core2"):
            if path.exists():
                import shutil
                shutil.rmtree(path)


def test_index_modulesDoNotTouchShardIoDirectly():
    """两份索引不得再直接调 loadShard/saveShard/prepareVectors。"""
    for module in (
        "neurova/knowledge/vector_index.py",
        "neurova/knowledge/foundation/ontology_vector_index.py",
    ):
        tree = ast.parse(Path(module).read_text(encoding="utf-8"))
        names = {node.attr for node in ast.walk(tree)
                 if isinstance(node, ast.Attribute)}
        assert "loadShard" not in names, module
        assert "saveShard" not in names, module
        assert "prepareVectors" not in names, module
