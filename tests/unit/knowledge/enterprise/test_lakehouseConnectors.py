# -*- coding: utf-8 -*-
"""W10 湖仓三连接器＋http_pull＋webhook（specs/2026-11-12 §11）：
假 httpx 响应→映射→admit 落事实＋凭据缺失 fail-closed＋水位增量＋占位 raise
消失＋webhook 签名错拒/重放拒/幂等重复零二次写/正常落 admit/开关 off 拒。
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from neurova.knowledge.enterprise.connectors_lakehouse import (
    HttpPullAdapter,
    SapOdataAdapter,
    SnowflakeAdapter,
    UnityCatalogAdapter,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


class FakeHttpxResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP %d" % self.status_code)


@pytest.fixture(autouse=True)
def lakehouseCredential(monkeypatch):
    monkeypatch.setenv("P4_TEST_TOKEN", "tok")


def _patchHttpGet(monkeypatch, mod, fakeGet):
    async def asyncGet(self, *args, **kwargs):
        return fakeGet(*args, **kwargs)

    monkeypatch.setattr(mod.httpx.AsyncClient, "get", asyncGet)


class TestLakehouseAdapters:
    def test_unityCatalogFetchMapsRows(self, monkeypatch, tmp_path):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod

        adapter = UnityCatalogAdapter(
            {"sourceType": "unity_catalog", "credential_env": "P4_TEST_TOKEN", "base_url": "https://uc.example",
             "table": "main.sales.orders"},
            "uc1", "default")
        _patchHttpGet(monkeypatch, mod, lambda *a, **kw: FakeHttpxResponse(
            {"rows": [{"id": 1, "city": "shanghai"}]}))
        batch = asyncio.run(adapter.fetchBatch(None, 100))
        assert batch.rows == [{"id": 1, "city": "shanghai"}]
        assert batch.hasMore is False

    def test_snowflakeWatermarkCursor(self, monkeypatch, tmp_path):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod

        adapter = SnowflakeAdapter(
            {"sourceType": "snowflake", "credential_env": "P4_TEST_TOKEN", "base_url": "https://sf.example",
             "query": "SELECT id FROM orders", "watermark_column": "id"},
            "sf1", "default")
        _patchHttpGet(monkeypatch, mod, lambda *a, **kw: FakeHttpxResponse(
            {"rows": [{"id": 1}, {"id": 2}]}))
        batch = asyncio.run(adapter.fetchBatch(None, 2))
        assert batch.hasMore is True
        assert json.loads(batch.nextCursor.token)["watermark"] == 2, \
            "水位增量复用 connectors_sql 水位形状"

    @pytest.mark.parametrize("watermark", [0, -1, 3])
    def test_snowflakeWatermarkParamsKeepNumericValues(self, monkeypatch, watermark):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod
        from neurova.knowledge.enterprise.protocols import SourceCursor

        requests = []

        def fakeGet(url, headers=None, params=None, timeout=None):
            requests.append(dict(params or {}))
            return FakeHttpxResponse({"rows": [{"id": watermark + 1}]})

        _patchHttpGet(monkeypatch, mod, fakeGet)
        adapter = SnowflakeAdapter(
            {"sourceType": "snowflake", "credential_env": "P4_TEST_TOKEN",
             "base_url": "https://sf.example", "query": "SELECT id FROM orders",
             "watermark_column": "id"}, "sf-zero", "default")

        cursor = SourceCursor(json.dumps({"watermark": watermark}))
        asyncio.run(adapter.fetchBatch(cursor, 10))

        assert requests[0]["watermark"] == watermark

    def test_snowflakeShortFinalBatchReturnsCheckpoint(self, monkeypatch):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod

        _patchHttpGet(monkeypatch, mod,
                       lambda *args, **kwargs: FakeHttpxResponse({"rows": [{"id": 5}]}))
        adapter = SnowflakeAdapter(
            {"sourceType": "snowflake", "credential_env": "P4_TEST_TOKEN",
             "base_url": "https://sf.example", "query": "SELECT id FROM orders",
             "watermark_column": "id"}, "sf-tail", "default")

        batch = asyncio.run(adapter.fetchBatch(None, 10))

        assert batch.hasMore is False
        assert json.loads(batch.nextCursor.token)["watermark"] == 5

    def test_snowflakeRepeatedWatermarkRaisesDiagnostic(self, monkeypatch):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod

        _patchHttpGet(monkeypatch, mod,
                       lambda *args, **kwargs: FakeHttpxResponse({"rows": [{"id": 0}]}))
        adapter = SnowflakeAdapter(
            {"sourceType": "snowflake", "credential_env": "P4_TEST_TOKEN",
             "base_url": "https://sf.example", "query": "SELECT id FROM orders",
             "watermark_column": "id"}, "sf-loop", "default")
        first = asyncio.run(adapter.fetchBatch(None, 1))

        with pytest.raises(ValueError, match="水位未前进"):
            asyncio.run(adapter.fetchBatch(first.nextCursor, 1))

    @pytest.mark.parametrize("lastRow", [{}, {"id": None}, {"id": ""}, {"id": -2}])
    def testInvalidWatermarkCannotEraseOrRewindCheckpoint(self, monkeypatch, lastRow):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod
        from neurova.knowledge.enterprise.protocols import SourceCursor

        _patchHttpGet(monkeypatch, mod,
                       lambda *args, **kwargs: FakeHttpxResponse({"rows": [lastRow]}))
        adapter = SnowflakeAdapter(
            {"sourceType": "snowflake", "credential_env": "P4_TEST_TOKEN",
             "base_url": "https://sf.example", "query": "orders",
             "watermark_column": "id"}, "sf-invalid", "default")
        with pytest.raises(ValueError, match="水位"):
            asyncio.run(adapter.fetchBatch(SourceCursor(json.dumps({"watermark": 0})), 1))

    def test_sapOdataSkiptoken(self, monkeypatch, tmp_path):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod

        adapter = SapOdataAdapter(
            {"sourceType": "sap_odata", "credential_env": "P4_TEST_TOKEN", "base_url": "https://sap.example",
             "entity_set": "OrdersSet"}, "sap1", "default")
        _patchHttpGet(monkeypatch, mod, lambda *a, **kw: FakeHttpxResponse(
            {"value": [{"id": 1}], "__next": "sk-9"}))
        batch = asyncio.run(adapter.fetchBatch(None, 1))
        assert batch.hasMore is True
        assert batch.nextCursor.token == "sk-9", "$skiptoken 分页 cursor"

    def test_credentialMissingFailClosed(self, monkeypatch, tmp_path):
        adapter = UnityCatalogAdapter(
            {"sourceType": "unity_catalog", "base_url": "https://uc.example",
             "table": "t", "credential_env": "P4_MISSING_TOKEN"},
            "uc2", "default")
        health = asyncio.run(adapter.health())
        assert health.status == "error" and "凭据缺失" in health.reason, \
            "凭据缺失 fail-closed（env 指针未设置）"

    def test_httpPullPlaceholderRaiseGone(self, tmp_path):
        """registry 占位 raise 消失——http_pull 接线（批 C3 欠账清）。"""
        from neurova.knowledge.enterprise.registry import buildAdapter

        adapter = buildAdapter({"sourceType": "http_pull", "credential_env": "P4_TEST_TOKEN",
                                "url": "https://x.example/rows"}, "hp1", "default")
        assert type(adapter).__name__ == "HttpPullAdapter"


    @pytest.mark.parametrize("adapterClass,descriptor", [
        (UnityCatalogAdapter, {"sourceType": "unity_catalog", "credential_env": "P4_TEST_TOKEN", "base_url": "https://uc.example", "table": "t"}),
        (SnowflakeAdapter, {"sourceType": "snowflake", "credential_env": "P4_TEST_TOKEN", "base_url": "https://sf.example", "query": "SELECT id FROM t", "watermark_column": "id"}),
        (SapOdataAdapter, {"sourceType": "sap_odata", "credential_env": "P4_TEST_TOKEN", "base_url": "https://sap.example", "entity_set": "Orders"}),
        (HttpPullAdapter, {"sourceType": "http_pull", "credential_env": "P4_TEST_TOKEN", "url": "https://x.example/rows"}),
    ])
    def test_fetchFailureRaisesInsteadOfEmptySuccess(self, monkeypatch, adapterClass, descriptor):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod

        def boom(*args, **kwargs):
            raise ConnectionError("upstream unavailable")

        _patchHttpGet(monkeypatch, mod, boom)
        adapter = adapterClass(descriptor, "failure-source", "default")
        with pytest.raises(ConnectionError, match="upstream unavailable"):
            asyncio.run(adapter.fetchBatch(None, 10))

    @pytest.mark.parametrize("adapterClass,descriptor", [
        (UnityCatalogAdapter, {"sourceType": "unity_catalog", "credential_env": "P4_TEST_TOKEN", "base_url": "https://uc.example"}),
        (SnowflakeAdapter, {"sourceType": "snowflake", "credential_env": "P4_TEST_TOKEN", "base_url": "https://sf.example"}),
        (SapOdataAdapter, {"sourceType": "sap_odata", "credential_env": "P4_TEST_TOKEN", "base_url": "https://sap.example"}),
        (HttpPullAdapter, {"sourceType": "http_pull"}),
    ])
    def test_missingRequiredConfigRaisesInsteadOfEmptySuccess(self, adapterClass, descriptor):
        adapter = adapterClass(descriptor, "missing-config", "default")
        with pytest.raises(ValueError):
            asyncio.run(adapter.fetchBatch(None, 10))

    @pytest.mark.parametrize("adapterClass,descriptor,payload", [
        (UnityCatalogAdapter, {"sourceType": "unity_catalog", "credential_env": "P4_TEST_TOKEN", "base_url": "https://uc.example", "table": "t"}, {"unexpected": []}),
        (SnowflakeAdapter, {"sourceType": "snowflake", "credential_env": "P4_TEST_TOKEN", "base_url": "https://sf.example", "query": "SELECT id FROM t", "watermark_column": "id"}, {"unexpected": []}),
        (SapOdataAdapter, {"sourceType": "sap_odata", "credential_env": "P4_TEST_TOKEN", "base_url": "https://sap.example", "entity_set": "Orders"}, {"unexpected": []}),
        (HttpPullAdapter, {"sourceType": "http_pull", "credential_env": "P4_TEST_TOKEN", "url": "https://x.example/rows"}, {"unexpected": []}),
    ])
    def test_malformedPayloadRaisesInsteadOfEmptySuccess(self, monkeypatch, adapterClass, descriptor, payload):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod

        _patchHttpGet(monkeypatch, mod, lambda *args, **kwargs: FakeHttpxResponse(payload))
        adapter = adapterClass(descriptor, "malformed-source", "default")
        with pytest.raises(ValueError):
            asyncio.run(adapter.fetchBatch(None, 10))

    def test_httpPullServerPaginationAdvances(self, monkeypatch):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod

        adapter = HttpPullAdapter(
            {"sourceType": "http_pull", "credential_env": "P4_TEST_TOKEN", "url": "https://x.example/rows",
             "pagination": "offset", "limit_param": "limit"},
            "hp-page", "default")
        calls = []

        def fakeGet(url, headers=None, params=None, timeout=None):
            calls.append(dict(params or {}))
            offset = int((params or {}).get("offset", 0))
            pageSize = int((params or {}).get("limit", 3))
            return FakeHttpxResponse({"rows": [{"id": i} for i in range(offset, min(offset + pageSize, 5))]})

        _patchHttpGet(monkeypatch, mod, fakeGet)
        first = asyncio.run(adapter.fetchBatch(None, 3))
        assert [row["id"] for row in first.rows] == [0, 1, 2]
        assert first.hasMore is True
        assert json.loads(first.nextCursor.token)["offset"] == 3

        second = asyncio.run(adapter.fetchBatch(first.nextCursor, 3))
        assert [row["id"] for row in second.rows] == [3, 4]
        assert second.hasMore is False
        assert calls == [{"offset": 0, "limit": 3}, {"offset": 3, "limit": 3}]


class TestHttpPullFetch:
    def test_fetchAndCursor(self, monkeypatch, tmp_path):
        import neurova.knowledge.enterprise.connectors_lakehouse as mod

        adapter = HttpPullAdapter(
            {"sourceType": "http_pull", "credential_env": "P4_TEST_TOKEN", "url": "https://x.example/rows",
             "rows_path": "rows"}, "hp2", "default")
        payload = {"rows": [{"id": i} for i in range(5)]}
        _patchHttpGet(monkeypatch, mod, lambda *a, **kw: FakeHttpxResponse(payload))
        batch = asyncio.run(adapter.fetchBatch(None, 3))
        assert len(batch.rows) == 3 and batch.hasMore is True
        batch2 = asyncio.run(adapter.fetchBatch(batch.nextCursor, 3))
        assert len(batch2.rows) == 2 and batch2.hasMore is False, "水位增量两批＋hasMore 边界"
