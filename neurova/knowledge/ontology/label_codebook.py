# -*- coding: utf-8 -*-
"""O5 本体标签码本：现有 ontology 标签 + 本地 bge embedding → 原型候选。

不新造标签源：主体已挂的 `type_term_id` 就是语义标签，主体名/别名作文本；
本地 `bge-small-zh-v1.5` 出向量，确定性 k-means 出簇，高纯度簇自动晋升为
候选入队（approve 才写本体）。零外部 API、零 LLM。
"""
from __future__ import annotations

import json
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

DEFAULT_K = 12
DEFAULT_SOURCE = "ontology-label-codebook"
GENERIC_LABELS = frozenset({
    "concept", "entity", "event", "tool", "location", "time", "memory",
    "skill", "person", "object", "relation", "概念", "实体", "事件", "代理",
    "对象", "关系",
})
_STOP_WORDS = frozenset({
    "的", "了", "是", "在", "我", "有", "和", "就", "不", "人", "都", "一",
    "上", "也", "很", "到", "说", "要", "去", "你", "会", "着", "没有",
    "看", "好", "自己", "这", "那", "它", "他", "她", "们", "把", "被",
    "让", "使", "给", "请", "帮", "可以", "能", "需要", "应该", "可能",
    "什么", "怎么", "怎样", "如何", "为什么", "哪里", "哪个", "哪些",
    "现在", "今天", "明天", "昨天", "之前", "之后", "时候", "相关",
    "问题", "东西", "模块", "系统", "机制", "能力", "方案", "设计",
})


def loadLabeledEntities(
    store: Any,
    *,
    agentId: str = "default",
    tenantId: str = "default",
    limit: int = 2000,
) -> List[Dict[str, str]]:
    """取已挂类型 term 的 active 主体：主体名+别名为文本，term label 为标签。"""
    rows = store.queryReadOnly(
        "SELECT s.subject_key, s.canonical_label, s.aliases_json,"
        " s.type_term_id, t.label AS term_label"
        " FROM knowledge_subjects s"
        " LEFT JOIN ontology_terms t ON t.tenant_id = s.tenant_id"
        " AND t.term_id = s.type_term_id"
        " WHERE s.agent_id = ? AND s.tenant_id = ? AND s.status = 'active'"
        " AND s.type_term_id IS NOT NULL AND s.type_term_id != ''"
        " AND (s.merged_into IS NULL OR s.merged_into = '')"
        " ORDER BY s.subject_key LIMIT ?",
        (str(agentId), str(tenantId), max(1, int(limit))),
    )
    out: List[Dict[str, str]] = []
    for row in rows:
        label = str(row.get("term_label") or row.get("type_term_id") or "").strip()
        if not label:
            continue
        try:
            aliases = json.loads(row.get("aliases_json") or "[]") or []
        except (TypeError, ValueError):
            aliases = []
        text = " ".join(
            [str(row.get("canonical_label") or "")]
            + [str(alias) for alias in aliases if str(alias).strip()]
        ).strip()
        if not text:
            continue
        out.append({
            "entityKey": str(row["subject_key"]),
            "text": text,
            "label": label,
        })
    return out


def embedTexts(texts: Sequence[str], engine: Any = None) -> List[List[float]]:
    """本地 embedding：缺模型/初始化失败显式报错，不返回零向量冒充。"""
    if engine is None:
        from neurova.embedding import ONNXEmbeddingEngine

        engine = ONNXEmbeddingEngine(auto_download=False)
    if not engine.initialize_sync():
        raise RuntimeError("本地 embedding 引擎不可用（模型未装载）")
    result = engine.encode_batch(list(texts))
    vectors = list(getattr(result, "vectors", []) or [])
    if len(vectors) != len(texts):
        raise RuntimeError(
            "embedding 条数不一致：%s != %s" % (len(vectors), len(texts))
        )
    return vectors


def _clusterKeywordLabel(
    texts: Sequence[str], indices: Sequence[int]
) -> Optional[Tuple[str, float]]:
    """簇内共享关键词：用 jieba 切词 + 文档频率，至少 2 条成员共现才算。"""
    if not indices:
        return None
    import jieba

    freq: Counter = Counter()
    firstSeen: Dict[str, int] = {}
    for index in indices:
        seen = set()
        for token in jieba.cut(str(texts[index] or "")):
            word = str(token).strip()
            if (
                len(word) < 2
                or word in _STOP_WORDS
                or word.lower() in GENERIC_LABELS
                or word.isdigit()
                or word in seen
            ):
                continue
            seen.add(word)
            if word not in firstSeen:
                firstSeen[word] = len(firstSeen)
            freq[word] += 1
    candidates = [
        (word, count) for word, count in freq.items()
        if count >= 2
    ]
    if not candidates:
        return None
    word, count = sorted(
        candidates,
        key=lambda item: (-item[1], firstSeen.get(item[0], 999), item[0]),
    )[0]
    return word, round(count / len(indices), 4)


def labelCodebookCandidates(
    entities: Sequence[Dict[str, str]],
    vectors: Sequence[Sequence[float]],
    *,
    k: int = DEFAULT_K,
) -> Dict[str, Any]:
    """实体标签向量 → 码本 → 原型候选；标签优先簇内共享关键词，其次类型 term。"""
    from neurova.benchmark.discrete_codebook import buildCodebook, prototypeCandidates

    if len(entities) != len(vectors):
        raise ValueError("实体与向量条数不一致")
    labels = [str(entity.get("label") or "") for entity in entities]
    texts = [str(entity.get("text") or "") for entity in entities]

    def _resolve(
        code: int, indices: List[int]
    ) -> Optional[Tuple[str, str, float]]:
        keyword = _clusterKeywordLabel(texts, indices)
        if keyword is not None:
            return keyword[0], "cluster-keyword", keyword[1]
        counts = Counter(labels[index] for index in indices)
        if not counts:
            return None
        top, count = sorted(
            counts.items(), key=lambda item: (-item[1], item[0])
        )[0]
        return top, "entity-type", round(count / len(indices), 4)

    model = buildCodebook(vectors, k=k)
    candidates = prototypeCandidates(
        model, vectors, labels, labelResolver=_resolve
    )
    for candidate in candidates:
        label = str(candidate.get("suggestedLabel") or "")
        generic = label.lower() in GENERIC_LABELS
        if generic:
            candidate["status"] = "pending"
        elif candidate.get("labelSource") == "cluster-keyword":
            candidate["status"] = (
                "auto_promoted"
                if candidate.get("support", 0) >= 2
                and float(candidate.get("labelCoverage") or 0.0) >= 0.5
                else "pending"
            )
        candidate["memberKeys"] = [
            str(entities[index].get("entityKey") or "")
            for index in candidate.get("memberIndices") or []
            if str(entities[index].get("entityKey") or "")
        ]
    return {
        "entityCount": len(entities),
        "k": int(k),
        "candidateCount": len(candidates),
        "autoPromoted": sum(
            1 for candidate in candidates
            if candidate.get("status") == "auto_promoted"
        ),
        "pending": sum(
            1 for candidate in candidates
            if candidate.get("status") != "auto_promoted"
        ),
        "candidates": candidates,
    }


def buildLabelPrototypes(
    store: Any,
    *,
    k: int = DEFAULT_K,
    path: Any = None,
    engine: Any = None,
    source: str = DEFAULT_SOURCE,
) -> Dict[str, Any]:
    """一条命令：读本体标签 → embedding → 候选；给 path 则幂等入队。"""
    entities = loadLabeledEntities(store)
    if not entities:
        return {
            "entityCount": 0, "k": int(k), "candidateCount": 0,
            "autoPromoted": 0, "pending": 0, "candidates": [],
            "enqueued": 0, "source": source,
        }
    vectors = embedTexts([entity["text"] for entity in entities], engine=engine)
    report = labelCodebookCandidates(entities, vectors, k=k)
    enqueued: List[Dict[str, Any]] = []
    if path is not None:
        from neurova.knowledge.ontology.prototype_queue import enqueueCandidates

        enqueued = enqueueCandidates(path, report["candidates"], source=source)
    report.update({"enqueued": len(enqueued), "source": source})
    return report


__all__ = [
    "DEFAULT_K",
    "buildLabelPrototypes",
    "embedTexts",
    "labelCodebookCandidates",
    "loadLabeledEntities",
]
