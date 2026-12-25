# -*- coding: utf-8 -*-
"""条目治理投影批量查询回归判据（启动性能 2026-12-25）。

根因：EntryLedger.syncFromEntries / verifyProjection 逐条目调用
store.activeNarrativeFact()（N 条 → 2N 次 SQLite 查询）；实测 123 条条目仅
activeNarrativeFact 就耗 1.37s，是 KnowledgeRepository 构造（默认 Agent 启动
初始化 KnowledgeRetriever 时触发）的主要成本。批量装载 activeNarrativeFacts
一次建立查找表即可把 N+1 降为 1 次扫描。
"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.entry_ledger import EntryLedger
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.narratives import FOUNDATION_DB_NAME
from neurova.knowledge.repository import KnowledgeRepository

ENV_FLAG = "NEUROVA_KB_NARRATIVE_STORE"


class TestEntryLedgerBatchLookup:
    def _seedRepo(self, tmp_path, monkeypatch):
        monkeypatch.setenv(ENV_FLAG, "on")
        repo = KnowledgeRepository(str(tmp_path / "kb"))
        repo.create_knowledge("default", "条目一", "条目一正文用于治理投影批量查询验证。", owner_user_id="u1")
        repo.create_knowledge("default", "条目二", "条目二正文用于治理投影批量查询验证。", owner_user_id="u1")
        return repo

    def testSyncFromEntriesDoesNotQueryPerItem(self, tmp_path, monkeypatch):
        repo = self._seedRepo(tmp_path, monkeypatch)
        store = KnowledgeFactStore(str(tmp_path / "kb" / FOUNDATION_DB_NAME))
        ledger = EntryLedger(store)
        perItemCalls = []
        batchCalls = []
        originalPerItem = store.activeNarrativeFact
        originalBatch = store.activeNarrativeFacts

        def _spyPerItem(*args, **kwargs):
            perItemCalls.append(args)
            return originalPerItem(*args, **kwargs)

        def _spyBatch(*args, **kwargs):
            batchCalls.append(args)
            return originalBatch(*args, **kwargs)

        monkeypatch.setattr(store, "activeNarrativeFact", _spyPerItem)
        monkeypatch.setattr(store, "activeNarrativeFacts", _spyBatch)
        try:
            report = ledger.syncFromEntries(repo._items)
        finally:
            store.close()

        assert report["admitted"] == 0 and report["retracted"] == 0
        assert perItemCalls == [], (
            "syncFromEntries 仍逐条查 activeNarrativeFact（N+1）：%d 次" % len(perItemCalls)
        )
        assert any(args == ("default",) for args in batchCalls), (
            "应按 agent 一次批量装载 activeNarrativeFacts"
        )

    def testVerifyProjectionDoesNotQueryPerItem(self, tmp_path, monkeypatch):
        repo = self._seedRepo(tmp_path, monkeypatch)
        store = KnowledgeFactStore(str(tmp_path / "kb" / FOUNDATION_DB_NAME))
        ledger = EntryLedger(store)
        perItemCalls = []
        originalPerItem = store.activeNarrativeFact

        def _spyPerItem(*args, **kwargs):
            perItemCalls.append(args)
            return originalPerItem(*args, **kwargs)

        monkeypatch.setattr(store, "activeNarrativeFact", _spyPerItem)
        try:
            drift = ledger.verifyProjection(repo._items)
        finally:
            store.close()

        assert drift == []
        assert perItemCalls == [], (
            "verifyProjection 仍逐条查 activeNarrativeFact（N+1）：%d 次" % len(perItemCalls)
        )

    def testBatchLookupPreservesTenantIsolation(self, tmp_path, monkeypatch):
        """同内容不同租户的治理行不得互认（tenant 必须进查找键）。"""
        repo = self._seedRepo(tmp_path, monkeypatch)
        store = KnowledgeFactStore(str(tmp_path / "kb" / FOUNDATION_DB_NAME))
        ledger = EntryLedger(store)
        try:
            # 给 default 条目在另一租户下再写一条 active 治理行；批量查找仍须认 default 那条
            items = {aid: [dict(it) for it in its] for aid, its in repo._items.items()}
            item = items["default"][0]
            item["tenant_id"] = "tenant-other"
            drift = ledger.verifyProjection(items)
            assert drift, "跨租户条目缺自己的 active 治理行必须报分叉，不能误认 default 租户行"
        finally:
            store.close()