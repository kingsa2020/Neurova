# -*- coding: utf-8 -*-
"""A-7：知识库整串子串扫描旧检索已退役——所有检索统一走 search_visible_items。

旧 ``KnowledgeRepository.search_knowledge(agent_id, query, ...)`` 是整串
``q in title.lower()/content.lower()`` 顺序扫描：无分词、无排序、首命中即停，
且不经过可见性/租户/状态过滤；生产已零调用，仅测试仍在调。按 R7 退役，
杜绝后续误接旧路径把中文召回退化回子串匹配。
"""
from __future__ import annotations


def testLegacyAgentScopedSearchRetired():
    from neurova.knowledge.repository import KnowledgeRepository

    assert not hasattr(KnowledgeRepository, "search_knowledge"), (
        "search_knowledge 旧路径（整串子串扫描/无排序/绕可见性）必须退役，"
        "检索统一走 search_visible_items"
    )
