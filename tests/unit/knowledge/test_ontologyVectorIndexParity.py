# -*- coding: utf-8 -*-
"""AH-4a 对拍（R7 偏离 D-AH3=B 的补偿②）：本体薄壳 vs 条目索引同语料逐值同判。

两份索引类并存期间，四件共有事——分片、版本、ANN、增量——必须行为一致：

- **向量**：同一嵌入文本喂同一引擎，两侧向量与得分逐值相等（浮点容差 1e-9）；
- **排序**：同一查询的 top-k 顺序一致；
- **版本语义**：内容不变 revision 不进位；真实内容变更恰好进位一次（同一
  `stampRevision` 原子件，两边都不许自建第二套进位口径）；
- **删除语义**：删除行在下一次 ensure 后从分片剔除。

对拍语料刻意构造「主体嵌入文本 == 条目嵌入文本」：条目 `title`（无正文）与
主体 `canonical_label`（无别名无类型）产出同一文本，向量空间可比。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.repository import KnowledgeRepository
from neurova.knowledge.vector_shard_io import readRevision, shardPath

AGENT = "agent_parity"
TENANT = "tenant_parity"
ALICE = {"user_id": "1", "username": "a", "role": "user", "neuser_id": "1"}


class StubEngine:
    """确定性 embedding 桩：词袋 one-hot（两侧索引共用同一引擎实例形状）。"""

    VOCAB = ["quantum", "rust", "async", "cookie", "recipe", "travel", "sales", "plan"]

    def encode(self, text):
        t = (text or "").lower()
        return [1.0 if w in t else 0.0 for w in self.VOCAB]

    def encodeOrNone(self, text):
        return self.encode(text)


def _entrySide(tmp_path, titles):
    repo = KnowledgeRepository(str(tmp_path / "entry_repo"))
    for title in titles:
        repo.create_knowledge("a", title=title, content="", owner_user_id="1")
    from neurova.knowledge.vector_index import KnowledgeVectorIndex

    index = KnowledgeVectorIndex(str(tmp_path / "entry_vec"), engine=StubEngine())
    index.ensure_indexed(repo, ALICE)
    return index


def _subjectSide(tmp_path, labels):
    store = KnowledgeFactStore(":memory:")
    for label in labels:
        store.upsertSubject(AGENT, label, tenantId=TENANT)
    from neurova.knowledge.foundation.ontology_vector_index import OntologyVectorIndex

    index = OntologyVectorIndex(str(tmp_path / "onto_vec"), engine=StubEngine(),
                                annBackend=None)
    index.ensure_indexed(store, TENANT, AGENT)
    return store, index


def test_sameTextSameVectorAndTopOrder(tmp_path):
    """同文本同引擎：两侧得分逐值相等（容差 1e-9），top-k 顺序一致。"""
    titles = ["quantum corp", "travel corp"]
    entryIndex = _entrySide(tmp_path, titles)
    _store, ontoIndex = _subjectSide(tmp_path, titles)

    entryHits = entryIndex.search("quantum", ALICE, top_k=2)
    ontoHits = ontoIndex.search("quantum", TENANT, AGENT, limit=2)

    entryByTitle = {h["title"]: h["score"] for h in entryHits}
    ontoByTitle = {h["title"]: h["score"] for h in ontoHits}
    assert set(entryByTitle) == set(ontoByTitle), "两侧命中的文本集合必须一致"
    for title, score in entryByTitle.items():
        assert abs(score - ontoByTitle[title]) <= 1e-9, \
            f"同文本向量得分漂移: {title}: {score} vs {ontoByTitle[title]}"
    assert [h["title"] for h in entryHits] == [h["title"] for h in ontoHits], \
        "top-k 顺序必须一致"


def test_revisionSemanticsParity(tmp_path):
    """版本语义：不变不进位；真实变更恰好进位一次（同一原子件口径）。"""
    titles = ["quantum corp", "travel corp"]
    repo = KnowledgeRepository(str(tmp_path / "entry_repo"))
    for title in titles:
        repo.create_knowledge("a", title=title, content="", owner_user_id="1")
    from neurova.knowledge.vector_index import KnowledgeVectorIndex

    entryIndex = KnowledgeVectorIndex(str(tmp_path / "entry_vec"), engine=StubEngine())
    entryIndex.ensure_indexed(repo, ALICE)

    store = KnowledgeFactStore(":memory:")
    keyA = store.upsertSubject(AGENT, "quantum corp", tenantId=TENANT)
    keyB = store.upsertSubject(AGENT, "travel corp", tenantId=TENANT)
    from neurova.knowledge.foundation.ontology_vector_index import OntologyVectorIndex

    ontoIndex = OntologyVectorIndex(str(tmp_path / "onto_vec"), engine=StubEngine(),
                                    annBackend=None)
    ontoIndex.ensure_indexed(store, TENANT, AGENT)

    entryShard = shardPath(Path(tmp_path / "entry_vec"), "knowledge_vectors", "1")
    ontoShard = shardPath(Path(tmp_path / "onto_vec"), "ontology_subjects",
                          "%s_%s" % (TENANT, AGENT))
    entryV0 = readRevision(entryShard)
    ontoV0 = readRevision(ontoShard)

    # 无变化再跑一轮：两侧都不进位
    entryIndex.ensure_indexed(repo, ALICE)
    ontoIndex.ensure_indexed(store, TENANT, AGENT)
    assert readRevision(entryShard) == entryV0, "条目侧无变化不应进位"
    assert readRevision(ontoShard) == ontoV0, "本体侧无变化不应进位"

    # 真实变更：条目改标题、主体加别名 → 两侧恰好各进位一次
    repo.create_knowledge("a", title="quantum corp ltd", content="", owner_user_id="1")
    store.upsertSubject(AGENT, "quantum corp", aliases=["QC"], tenantId=TENANT)
    entryIndex.ensure_indexed(repo, ALICE)
    ontoIndex.ensure_indexed(store, TENANT, AGENT)
    entryV1 = readRevision(entryShard)
    ontoV1 = readRevision(ontoShard)
    assert entryV1[0] == entryV0[0] + 1, f"条目侧变更应恰好进位一次: {entryV0} -> {entryV1}"
    assert ontoV1[0] == ontoV0[0] + 1, f"本体侧变更应恰好进位一次: {ontoV0} -> {ontoV1}"
    assert ontoV1[1] != ontoV0[1], "内容指纹必须随真实变更变化"
    assert keyA and keyB


def test_deletionSemanticsParity(tmp_path):
    """删除语义：删除行在下一次 ensure 后从分片剔除（desired 集合同判）。"""
    titles = ["quantum corp", "travel corp"]
    repo = KnowledgeRepository(str(tmp_path / "entry_repo"))
    made = [repo.create_knowledge("a", title=t, content="", owner_user_id="1")
            for t in titles]
    from neurova.knowledge.vector_index import KnowledgeVectorIndex

    entryIndex = KnowledgeVectorIndex(str(tmp_path / "entry_vec"), engine=StubEngine())
    entryIndex.ensure_indexed(repo, ALICE)

    store = KnowledgeFactStore(":memory:")
    key = store.upsertSubject(AGENT, "quantum corp", tenantId=TENANT)
    store.upsertSubject(AGENT, "travel corp", tenantId=TENANT)
    from neurova.knowledge.foundation.ontology_vector_index import OntologyVectorIndex

    ontoIndex = OntologyVectorIndex(str(tmp_path / "onto_vec"), engine=StubEngine(),
                                    annBackend=None)
    ontoIndex.ensure_indexed(store, TENANT, AGENT)

    # 两侧各删一行
    repo.delete_knowledge("a", made[0]["knowledge_id"])
    with store._lock:
        store._conn.execute("DELETE FROM knowledge_subjects WHERE subject_key = ?", (key,))
    entryIndex.ensure_indexed(repo, ALICE)
    ontoIndex.ensure_indexed(store, TENANT, AGENT)

    from neurova.knowledge.vector_shard_io import loadShard

    entryRecords, _ = loadShard(shardPath(Path(tmp_path / "entry_vec"),
                                          "knowledge_vectors", "1"))
    ontoRecords, _ = loadShard(shardPath(Path(tmp_path / "onto_vec"),
                                         "ontology_subjects",
                                         "%s_%s" % (TENANT, AGENT)))
    entryTitles = [r["title"] for r in entryRecords.values()]
    ontoTitles = [r["title"] for r in ontoRecords.values()]
    assert entryTitles == ["travel corp"], f"条目侧删除未剔除: {entryTitles}"
    assert ontoTitles == ["travel corp"], f"本体侧删除未剔除: {ontoTitles}"


@pytest.mark.parametrize("shardName", ["knowledge_vectors_1.json"])
def test_shardFormatsShareRevisionFileNaming(tmp_path, shardName):
    """分片与版本文件的命名同法：`<分片>.revision` 紧邻分片（单点 revisionPathFor）。"""
    from neurova.knowledge.vector_index import revisionPathFor

    shard = shardPath(Path(tmp_path), "knowledge_vectors", "1")
    assert shard.name == "knowledge_vectors_1.json"
    assert revisionPathFor(shard).name == "knowledge_vectors_1.revision"
    ontoShard = shardPath(Path(tmp_path), "ontology_subjects",
                          "%s_%s" % (TENANT, AGENT))
    assert ontoShard.name == "ontology_subjects_tenant_parity_agent_parity.json"
    from neurova.knowledge.vector_shard_io import revisionPathFor as ioRevisionPathFor

    assert ioRevisionPathFor(ontoShard) == revisionPathFor(ontoShard), \
        "版本文件命名必须只有一处实现"
