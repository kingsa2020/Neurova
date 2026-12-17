# -*- coding: utf-8 -*-
"""企业源租户级共享 P2（方案 §8.3-P2，2026-11-19 拍板全量实施）红灯。

- 源级策略：enterprise_source_configs.share_tenants（v57 列）——
  setShareTenants 落库/校验、loadConfig/listConfigs 回显；
- 投影式复制（设计决策：连接器凭据属源租户，目标租户不独立拉取——
  源租户每轮拉取成功后，同一批断言投影到目标租户分区）：
  qualifier.shared_from 注记血缘、mediumRef/sourceSpan 与源轮一致、
  内容键按租户分区各自幂等；投影数据参与目标租户冲突判定。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.api.endpoints import knowledge_enterprise as ke
from neurova.knowledge.enterprise.protocols import ChangeBatch, SourceCursor
from neurova.knowledge.enterprise.registry import (
    EnterpriseIngestor,
    getSourceRegistry,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

ADMIN = {"user_id": "9", "username": "admin", "role": "admin", "tenant_id": "default"}
VIEWER = {"user_id": "5", "username": "viewer", "role": "viewer", "tenant_id": "default"}
PREFIX = "/api/v1/knowledge"
TARGET = "tenant-b"


class RowsAdapter:
    """恒返回同一批行（hasMore=False）：第二轮靠内容键幂等零准入。"""

    def __init__(self, rows):
        self._rows = rows

    async def fetchBatch(self, cursor, limit):
        if cursor is not None and not cursor.isEmpty():
            return ChangeBatch(rows=[], nextCursor=None, hasMore=False)
        return ChangeBatch(rows=list(self._rows), nextCursor=None, hasMore=False)

    async def health(self):
        from neurova.knowledge.enterprise.protocols import SourceHealth

        return SourceHealth(status="ok", reason="")


@pytest.fixture
def kb(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "kb.db"))
    yield s
    s.close()


def _mkSource(kb, sourceId="src_share", rows=None, shareTenants=None):
    ingestor = EnterpriseIngestor(kb)
    OntologyTermRegistry(kb).register("row", "relation")
    descriptor = {
        "sourceType": "sql",
        "sourceId": sourceId,
        "dialect": "sqlite",
        "database": "legacy.db",
        "cursorColumn": "id",
        "columns": ["id"],
        "subject": {"column": "id"},
        "predicate": {"termId": "row"},
        "object": {"column": "id", "kind": "column"},
    }
    ingestor.saveConfig("default", sourceId, descriptor, enabled=True)
    if shareTenants is not None:
        ingestor.setShareTenants("default", sourceId, shareTenants)
    if rows is not None:
        getSourceRegistry().register(sourceId, "sql", RowsAdapter(rows))
    return ingestor


def _targetFacts(kb, subjectLabel="A"):
    """目标租户分区的事实（生产同款读法：candidateFactsForConflict）。"""
    return kb.candidateFactsForConflict(subjectLabel, "row", TARGET)


def _targetAssertions(kb):
    """目标租户分区的断言行（assertions 挂 fact_id，租户在 facts 上；
    v55 的 source_span_json 落在 assertions 表）。"""
    return kb._conn.execute(
        "SELECT a.medium_ref, a.source_span_json FROM knowledge_assertions a"
        " JOIN knowledge_facts f ON f.fact_id = a.fact_id"
        " WHERE f.tenant_id = ?", (TARGET,)).fetchall()


class TestShareTenantsPolicy:
    def test_setShareTenantsRoundtrips(self, kb):
        ingestor = _mkSource(kb)
        ingestor.setShareTenants("default", "src_share", [TARGET])
        assert ingestor.loadConfig("default", "src_share")["share_tenants"] == [TARGET]
        assert [c["share_tenants"] for c in ingestor.listConfigs("default")] == [[TARGET]]

    def test_setShareTenantsRejectsSelfTenant(self, kb):
        ingestor = _mkSource(kb)
        with pytest.raises(ValueError, match="自身"):
            ingestor.setShareTenants("default", "src_share", ["default"])

    def test_setShareTenantsEmptyClears(self, kb):
        ingestor = _mkSource(kb, shareTenants=[TARGET])
        ingestor.setShareTenants("default", "src_share", [])
        assert ingestor.loadConfig("default", "src_share")["share_tenants"] == []


class TestProjection:
    def test_ingestProjectsToShareTenants(self, kb):
        ingestor = _mkSource(kb, rows=[{"id": "A"}, {"id": "B"}],
                             shareTenants=[TARGET])
        result = asyncio_run(ingestor.runOnceAsync("default", "src_share"))

        assert result["admitted"] == 2
        assert result["projected"] == {TARGET: 2}
        rows = kb._conn.execute(
            "SELECT object_term FROM knowledge_facts WHERE tenant_id = ?"
            " ORDER BY object_term", (TARGET,)).fetchall()
        assert [r["object_term"] for r in rows] == ["A", "B"]
        for r in kb.candidateFactsForConflict("A", "row", TARGET):
            qualifier = r.get("qualifier") or {}
            assert qualifier.get("shared_from") == "default", "投影必须带血缘注记"

    def test_projectionIsIdempotentPerTenant(self, kb):
        ingestor = _mkSource(kb, rows=[{"id": "A"}], shareTenants=[TARGET])
        asyncio_run(ingestor.runOnceAsync("default", "src_share"))
        asyncio_run(ingestor.runOnceAsync("default", "src_share"))

        # 重放同一批：admission 的 admitted 计数是流水口径（折回已存在行也计入），
        # 幂等的硬判据是**事实行数不增**——源租户与目标租户分区各自一批
        assert len(_targetFacts(kb)) == 1

    def test_projectionKeepsLineage(self, kb):
        ingestor = _mkSource(kb, rows=[{"id": "A"}], shareTenants=[TARGET])
        asyncio_run(ingestor.runOnceAsync("default", "src_share"))

        rows = _targetAssertions(kb)
        assert rows, "目标租户分区必须有投影断言"
        for r in rows:
            assert str(r["medium_ref"] or "").startswith("source:src_share:"), (
                "投影断言的 medium_ref 必须与源轮同源")
            assert '"row": 0' in (r["source_span_json"] or ""), "投影必须保留行级血缘"

    def test_projectionFeedsTargetConflictJudge(self, kb):
        """投影数据参与目标租户冲突判定：同 (主体,谓词) 异客体开账。"""
        key = kb.upsertSubject("agent-1", "A", tenantId=TARGET)
        kb.upsertFact("agent-1", key, "row", "X", "目标租户既有说法", tenantId=TARGET)
        ingestor = _mkSource(kb, rows=[{"id": "A"}], shareTenants=[TARGET])
        asyncio_run(ingestor.runOnceAsync("default", "src_share"))

        from neurova.knowledge.foundation.conflict_judge import KnowledgeConflictJudge

        conflicts = KnowledgeConflictJudge(kb).detect(subjectLabel="A",
                                                      predicateTermId="row",
                                                      tenantId=TARGET)
        assert len(conflicts) == 1 and conflicts[0]["kind"] == "value"

    def test_noShareTenantsSkipsProjection(self, kb):
        ingestor = _mkSource(kb, rows=[{"id": "A"}])
        result = asyncio_run(ingestor.runOnceAsync("default", "src_share"))
        assert result.get("projected", {}) == {}
        assert _targetFacts(kb) == []


class TestShareTenantsEndpoints:
    @pytest.fixture
    def api(self, tmp_path, monkeypatch):
        s = KnowledgeFactStore(str(tmp_path / "kb.db"))
        monkeypatch.setattr(
            "neurova.api.endpoints.knowledge_enterprise._parts",
            lambda: (EnterpriseIngestor(s), getSourceRegistry(), s))
        app = FastAPI()
        app.include_router(ke.router, prefix=PREFIX)
        app.dependency_overrides[knowledge_auth.get_current_user_or_service] = lambda: dict(ADMIN)
        yield TestClient(app), s
        s.close()

    def test_putAndGetShareTenants(self, api, monkeypatch):
        client, store = api
        monkeypatch.setattr("neurova.api.endpoints.knowledge_enterprise.ensureTenantExists",
                            lambda tid: None)
        _mkSource(store)
        resp = client.put(f"{PREFIX}/enterprise/sources/src_share/share-tenants",
                          json={"tenant_ids": [TARGET]})
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["share_tenants"] == [TARGET]
        got = client.get(f"{PREFIX}/enterprise/sources/src_share/share-tenants")
        assert got.json()["data"]["share_tenants"] == [TARGET]

    def test_putRejectsSelfTenant(self, api, monkeypatch):
        client, store = api
        monkeypatch.setattr("neurova.api.endpoints.knowledge_enterprise.ensureTenantExists",
                            lambda tid: None)
        _mkSource(store)
        resp = client.put(f"{PREFIX}/enterprise/sources/src_share/share-tenants",
                          json={"tenant_ids": ["default"]})
        assert resp.status_code == 400

    def test_putRequiresAdmin(self, api, monkeypatch):
        client, store = api
        monkeypatch.setattr("neurova.api.endpoints.knowledge_enterprise.ensureTenantExists",
                            lambda tid: None)
        _mkSource(store)
        client.app.dependency_overrides[knowledge_auth.get_current_user_or_service] = (
            lambda: dict(VIEWER))
        resp = client.put(f"{PREFIX}/enterprise/sources/src_share/share-tenants",
                          json={"tenant_ids": [TARGET]})
        assert resp.status_code == 403


class CursorAdapter:
    """返回带 nextCursor 的单批；记录每次 fetchBatch 传入的游标（验证重放起点）。"""

    def __init__(self, rows, nextToken="cursor-1", hasMore=False):
        self._rows = list(rows)
        self._nextToken = nextToken
        self._hasMore = hasMore
        self.calls = []

    async def fetchBatch(self, cursor, limit):
        self.calls.append(None if cursor is None or cursor.isEmpty() else cursor.token)
        nextCursor = (SourceCursor(self._nextToken)
                      if self._nextToken is not None else None)
        return ChangeBatch(rows=list(self._rows), nextCursor=nextCursor,
                           hasMore=self._hasMore)

    async def health(self):
        from neurova.knowledge.enterprise.protocols import SourceHealth

        return SourceHealth(status="ok", reason="")


class TestProjectionFailureCursorRetention:
    """A4：投影失败不得推进游标越过该批，历史不得记 ok，下轮重放幂等补齐。"""

    def test_projectionFailure_keepsCursor_recordsError_andRetriesNextRound(
            self, kb, monkeypatch):
        targetOk = "tenant-b"
        targetFail = "tenant-c"
        ingestor = _mkSource(kb, rows=[{"id": "A"}],
                             shareTenants=[targetOk, targetFail])
        adapter = CursorAdapter([{"id": "A"}], nextToken="cursor-1")
        getSourceRegistry().register("src_share", "sql", adapter)
        realIngest = ingestor.ingestBatch
        fail = {"on": True}

        def flakyIngest(descriptor, rows, cursorToken="", tenantOverride="",
                        originTenant=""):
            if tenantOverride == targetFail and fail["on"]:
                raise RuntimeError("target projection exploded")
            return realIngest(descriptor, rows, cursorToken=cursorToken,
                              tenantOverride=tenantOverride, originTenant=originTenant)

        monkeypatch.setattr(ingestor, "ingestBatch", flakyIngest)
        saved = []
        realSave = ingestor.saveCursor

        def spySave(tenantId, sourceId, token):
            saved.append(token)
            return realSave(tenantId, sourceId, token)

        monkeypatch.setattr(ingestor, "saveCursor", spySave)

        result = asyncio_run(ingestor.runOnceAsync("default", "src_share"))

        assert result["projected"] == {targetOk: 1}, "已成功目标租户计数须保留"
        assert targetFail in (result.get("projection_errors") or {})
        assert "target projection exploded" in result["projection_errors"][targetFail]
        assert saved == [], "投影失败批不得保存新游标"
        assert ingestor.loadConfig("default", "src_share")["cursor"] == "", \
            "配置游标必须停在失败批之前"
        history = kb._conn.execute(
            "SELECT * FROM enterprise_sync_history WHERE source_id = 'src_share'"
            " ORDER BY started_at DESC, history_id DESC LIMIT 1").fetchone()
        assert history is not None and history["status"] != "ok", \
            "投影失败历史不得写 ok"
        assert targetFail in str(history["reason"] or "")
        assert str(history["cursor_after"] or "") == ""
        assert adapter.calls == [None], "失败批后必须中止本轮，不继续拉下一批"

        # 下一轮恢复：目标租户投影恢复成功，重放同一批并从旧游标推进
        fail["on"] = False
        adapter.calls.clear()
        saved.clear()
        recovered = asyncio_run(ingestor.runOnceAsync("default", "src_share"))

        assert recovered["projected"] == {targetOk: 1, targetFail: 1}
        assert "projection_errors" not in recovered
        assert adapter.calls == [None], "恢复轮必须从失败批之前的游标重放"
        assert saved == ["cursor-1"], "恢复成功后游标才推进"
        assert ingestor.loadConfig("default", "src_share")["cursor"] == "cursor-1"
        history = kb._conn.execute(
            "SELECT * FROM enterprise_sync_history WHERE source_id = 'src_share'"
            " ORDER BY started_at DESC, history_id DESC LIMIT 1").fetchone()
        assert history["status"] == "ok"
        assert str(history["cursor_after"] or "") == "cursor-1"
        # 源租户 ingest 重放幂等：目标与源分区各一行事实，不重复
        for tenant in ("default", targetOk, targetFail):
            count = kb._conn.execute(
                "SELECT COUNT(*) AS n FROM knowledge_facts WHERE tenant_id = ?",
                (tenant,)).fetchone()["n"]
            assert count == 1, "重放后 %s 分区事实应幂等唯一" % tenant

    def test_projectionFailure_withoutNextCursor_noAdvance_andHonestHistory(
            self, kb, monkeypatch):
        """边界：批 nextCursor=None 且投影失败——不崩、不推进、历史非 ok。"""
        ingestor = _mkSource(kb, rows=[{"id": "A"}], shareTenants=[TARGET])
        adapter = CursorAdapter([{"id": "A"}], nextToken=None)
        getSourceRegistry().register("src_share", "sql", adapter)
        ingestor.saveCursor("default", "src_share", "cursor-prev")

        realIngest = ingestor.ingestBatch

        def failingProjection(descriptor, rows, cursorToken="", tenantOverride="",
                              originTenant=""):
            if tenantOverride == TARGET:
                raise RuntimeError("none-cursor projection exploded")
            return realIngest(descriptor, rows, cursorToken=cursorToken,
                              tenantOverride=tenantOverride, originTenant=originTenant)

        monkeypatch.setattr(ingestor, "ingestBatch", failingProjection)
        result = asyncio_run(ingestor.runOnceAsync("default", "src_share"))

        assert "none-cursor projection exploded" in (
            result.get("projection_errors") or {}).get(TARGET, "")
        assert ingestor.loadConfig("default", "src_share")["cursor"] == "cursor-prev", \
            "nextCursor 为 None 时仍不得推进游标"
        history = kb._conn.execute(
            "SELECT * FROM enterprise_sync_history WHERE source_id = 'src_share'"
            " ORDER BY started_at DESC, history_id DESC LIMIT 1").fetchone()
        assert history["status"] != "ok"
        assert str(history["cursor_after"] or "") == "cursor-prev"

    def test_secondBatchProjectionFailure_keepsFirstBatchCursor(
            self, kb, monkeypatch):
        """多批：第一批成功游标已落盘，第二批投影失败不得越过第二批。"""
        class TwoBatchAdapter:
            def __init__(self):
                self.calls = []

            async def fetchBatch(self, cursor, limit):
                token = "" if cursor is None else cursor.token
                self.calls.append(token or None)
                if not token:
                    return ChangeBatch(rows=[{"id": "A"}],
                                       nextCursor=SourceCursor("cursor-1"),
                                       hasMore=True)
                if token == "cursor-1":
                    return ChangeBatch(rows=[{"id": "B"}],
                                       nextCursor=SourceCursor("cursor-2"),
                                       hasMore=False)
                return ChangeBatch(rows=[], nextCursor=None, hasMore=False)

            async def health(self):
                from neurova.knowledge.enterprise.protocols import SourceHealth

                return SourceHealth(status="ok", reason="")

        ingestor = _mkSource(kb, rows=None, shareTenants=[TARGET])
        adapter = TwoBatchAdapter()
        getSourceRegistry().register("src_share", "sql", adapter)
        realIngest = ingestor.ingestBatch

        def flakySecondBatch(descriptor, rows, cursorToken="", tenantOverride="",
                             originTenant=""):
            if tenantOverride == TARGET and any(r.get("id") == "B" for r in rows):
                raise RuntimeError("second batch projection exploded")
            return realIngest(descriptor, rows, cursorToken=cursorToken,
                              tenantOverride=tenantOverride, originTenant=originTenant)

        monkeypatch.setattr(ingestor, "ingestBatch", flakySecondBatch)
        saved = []
        realSave = ingestor.saveCursor

        def spySave(tenantId, sourceId, token):
            saved.append(token)
            return realSave(tenantId, sourceId, token)

        monkeypatch.setattr(ingestor, "saveCursor", spySave)

        result = asyncio_run(ingestor.runOnceAsync("default", "src_share"))

        assert result["projected"] == {TARGET: 1}
        assert TARGET in (result.get("projection_errors") or {})
        assert saved == ["cursor-1"], "仅第一批成功游标可落盘，第二批不得推进"
        assert ingestor.loadConfig("default", "src_share")["cursor"] == "cursor-1"
        assert adapter.calls == [None, "cursor-1"]
        history = kb._conn.execute(
            "SELECT * FROM enterprise_sync_history WHERE source_id = 'src_share'"
            " ORDER BY started_at DESC, history_id DESC LIMIT 1").fetchone()
        assert history["status"] != "ok"
        assert str(history["cursor_after"] or "") == "cursor-1"


def asyncio_run(coro):
    import asyncio

    return asyncio.new_event_loop().run_until_complete(coro)
