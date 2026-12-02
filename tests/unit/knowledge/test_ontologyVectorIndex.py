# -*- coding: utf-8 -*-
"""AH-4a 本体向量索引（独立薄壳）：租户边界 / 增量 / 安全字符化 / 原子件复用。

判据对齐计划 §5 AH-4a（D-AH3=B，只复用既有原子件、不复制整类实现）：

- `tenantId` 必填：search 空 → 空结果；ensure 空 → 边界错误。不默认 `default`、
  不跨租户回退（§3.1 租户硬约束）；
- 跨租户分片互不命中（按 `(tenant, agent)` 分文件，可见性由文件边界保证）；
- 分片名安全字符化：`../` 一类作用域不得产生越界路径；
- 指纹增量：未变零重算、改字重算、删除行剔除；
- 引擎变更整片重建（引擎身份写进分片头）；
- 行数上限截断必须标 `truncated`，不静默（§5 AH-4b 行上限条款在索引层落地）；
- AST 守卫：新模块不得出现 `_load_user/_save_user` 的整段复制，分片 IO 只走
  `vector_shard_io` 原子件（R7 偏离的补偿①）。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_vec"
TENANT = "tenant_vec"

#: AST 守卫点名：这些名字只能住在 vector_shard_io（单一事实源），本体薄壳里
#: 再定义一份就是第二套 load/save 实现（R6/R7）。
_ATOMIC_IO_NAMES = frozenset({
    "shardPath", "revisionPathFor", "readRevision", "stampRevision",
    "recordsDigest", "loadShard", "saveShard",
    "_load_user", "_save_user",
})


class StubEngine:
    """确定性 embedding 桩：词袋 one-hot（与既有向量测试同法，维度=固定 8）。"""

    VOCAB = ["quantum", "rust", "async", "cookie", "recipe", "travel", "sales", "plan"]

    def __init__(self, model_name: str = "stub-bge") -> None:
        self.model_name = model_name

    def encode(self, text):
        t = (text or "").lower()
        return [1.0 if w in t else 0.0 for w in self.VOCAB]

    def encodeOrNone(self, text):
        return self.encode(text)


@pytest.fixture()
def store():
    return KnowledgeFactStore(":memory:")


@pytest.fixture()
def vecDir(tmp_path):
    return tmp_path / "ontology_vec"


@pytest.fixture()
def index(vecDir):
    from neurova.knowledge.foundation.ontology_vector_index import OntologyVectorIndex

    return OntologyVectorIndex(str(vecDir), engine=StubEngine(), annBackend=None)


def _seed(store, *, label="quantum corp", alias=None, obj="上海",
          predicate="located_in", content="quantum sales plan", tenant=TENANT):
    key = store.upsertSubject(AGENT, label, aliases=alias, tenantId=tenant)
    factId = store.upsertFact(AGENT, key, predicate, obj, content, tenantId=tenant)
    return key, factId


def _subjectShard(vecDir, tenant=TENANT):
    from neurova.knowledge.vector_shard_io import loadShard, shardPath

    return loadShard(shardPath(Path(vecDir), "ontology_subjects", "%s_%s" % (tenant, AGENT)))


def test_missingTenantFailsClosed(store, index):
    """缺 tenantId：search 空结果、ensure 边界错误——不默认 default、不跨租户回退。"""
    _seed(store)
    assert index.search("quantum", "", AGENT) == []
    assert index.search("quantum", None, AGENT) == []
    with pytest.raises(ValueError):
        index.ensure_indexed(store, "", AGENT)
    with pytest.raises(ValueError):
        index.ensure_indexed(store, None, AGENT)


def test_crossTenantShardIsolation(store, index, vecDir):
    """同 agent 两租户同名空间：索引互不命中，分片文件各自独立。"""
    store.upsertSubject(AGENT, "quantum corp", tenantId="tenant_a")
    store.upsertSubject(AGENT, "travel corp", tenantId="tenant_b")
    index.ensure_indexed(store, "tenant_a", AGENT)
    index.ensure_indexed(store, "tenant_b", AGENT)

    hitsA = index.search("quantum", "tenant_a", AGENT)
    hitsB = index.search("quantum", "tenant_b", AGENT)
    assert [h["title"] for h in hitsA] == ["quantum corp"], "本租户必须命中自己的主体"
    assert all(h["title"] != "quantum corp" for h in hitsB), "租户 A 的主体不得被 B 命中"

    names = sorted(p.name for p in vecDir.iterdir())
    assert "ontology_subjects_tenant_a_agent_vec.json" in names
    assert "ontology_subjects_tenant_b_agent_vec.json" in names
    recordsA, _engineA = _subjectShard(vecDir, "tenant_a")
    assert "quantum corp" in [r["title"] for r in recordsA.values()]
    recordsB, _engineB = _subjectShard(vecDir, "tenant_b")
    assert "quantum corp" not in [r["title"] for r in recordsB.values()]


def test_shardNameSanitizedNoPathTraversal(store, index, vecDir, tmp_path):
    """作用域含 `../` 一类字符：文件名安全字符化，不产生越界路径。"""
    _seed(store, tenant="../evil")
    index.ensure_indexed(store, "../evil", AGENT)

    assert vecDir.is_dir(), "分片必须落在索引目录内"
    names = sorted(p.name for p in vecDir.iterdir())
    assert names, "索引必须已落盘"
    for name in names:
        assert ".." not in name, f"文件名残留路径穿越片段: {name}"
        assert name.startswith("ontology_"), f"越界文件名: {name}"
    # 分片内容仍可按同一字符化规则读回（不是悄悄丢弃这份数据）
    records, _engine = _subjectShard(vecDir, "../evil")
    assert records, "字符化作用域的索引必须可读回"


def test_ensureIncrementalChangeAndDelete(store, index, vecDir):
    """指纹增量：未变零重算；改别名重算该主体；删除后分片剔除。"""
    key, _factId = _seed(store)
    first = index.ensure_indexed(store, TENANT, AGENT)
    assert first["computed"] >= 2, "主体 1 + 事实 1 首建都要算"
    assert first["subject_count"] == 1 and first["fact_count"] == 1

    second = index.ensure_indexed(store, TENANT, AGENT)
    assert second["computed"] == 0, "未变数据必须零重算"

    # 别名进了嵌入文本 ⇒ 指纹变 ⇒ 该主体重算
    store.upsertSubject(AGENT, "quantum corp", aliases=["QC"], tenantId=TENANT)
    third = index.ensure_indexed(store, TENANT, AGENT)
    assert third["computed"] >= 1, "改字必须被指纹看见"

    # 删除主体与其事实 → 分片剔除（当前可见/存在集合之外的既有记录不再保留）
    with store._lock:
        store._conn.execute("DELETE FROM knowledge_subjects WHERE subject_key = ?", (key,))
        store._conn.execute("DELETE FROM knowledge_facts WHERE subject_key = ?", (key,))
    index.ensure_indexed(store, TENANT, AGENT)
    records, _engine = _subjectShard(vecDir)
    assert records == {}, "已删除主体必须从分片剔除"
    assert index.search("quantum", TENANT, AGENT) == []


def test_engineChangeRebuildsShard(store, vecDir):
    """引擎身份写进分片头：换引擎 → 整片重建，旧向量空间不得复用。"""
    from neurova.knowledge.foundation.ontology_vector_index import OntologyVectorIndex

    _seed(store)
    first = OntologyVectorIndex(str(vecDir), engine=StubEngine("m1"), annBackend=None)
    first.ensure_indexed(store, TENANT, AGENT)

    second = OntologyVectorIndex(str(vecDir), engine=StubEngine("m2"), annBackend=None)
    stats = second.ensure_indexed(store, TENANT, AGENT)
    assert stats["computed"] >= 2, "引擎变更必须整片重建"
    records, engineId = _subjectShard(vecDir)
    assert "m2" in engineId and "m1" not in engineId


def test_maxRowsTruncatesAndFlags(store, vecDir, monkeypatch):
    """行数上限：超限截断并标 truncated（读数面可见），不静默。"""
    from neurova.knowledge.foundation.ontology_vector_index import OntologyVectorIndex

    monkeypatch.setenv("NEUROVA_ONTOLOGY_VECTOR_MAX_ROWS", "2")
    # 上限在构造期解析（同 annMinRecords 同法）：先设 env 再建索引
    index = OntologyVectorIndex(str(vecDir), engine=StubEngine(), annBackend=None)
    for label in ("quantum corp", "travel corp", "async corp"):
        store.upsertSubject(AGENT, label, tenantId=TENANT)
    stats = index.ensure_indexed(store, TENANT, AGENT)
    assert stats["subject_count"] == 2, "超过行上限必须截断"
    assert stats["truncated"] is True, "截断必须显式上报，不静默"
    assert index.stats()["truncated"] is True, "截断标记必须在读数面可见"


def test_reusesAtomicIoHelpers():
    """R7 补偿①：本体薄壳不复制 IO 整段实现——分片读写只走 vector_shard_io。

    AST 判据：模块内不得出现原子件同名的函数定义（`_load_user/_save_user` 的
    整段复制同罪），且不得再出现 json.loads/json.dumps 的分片读写调用点。
    """
    import neurova.knowledge.foundation.ontology_vector_index as module

    source = Path(module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    offenders = [node.name for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name in _ATOMIC_IO_NAMES]
    assert not offenders, f"本体索引模块里出现了第二份 IO 实现: {offenders}"
    jsonCalls = [ast.unparse(node) for node in ast.walk(tree)
                 if isinstance(node, ast.Attribute)
                 and node.attr in ("loads", "dumps")]
    assert not jsonCalls, f"本体索引模块不应自带分片 JSON 读写（应走原子件）: {jsonCalls}"
    imported = any(
        (isinstance(node, ast.ImportFrom) and node.module == "neurova.knowledge.vector_shard_io")
        or (isinstance(node, ast.Import)
            and any(a.name == "neurova.knowledge.vector_shard_io" for a in node.names))
        for node in ast.walk(tree)
    )
    assert imported, "本体索引必须复用 vector_shard_io 原子件"
