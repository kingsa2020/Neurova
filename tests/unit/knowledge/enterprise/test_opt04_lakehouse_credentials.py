"""OPT-04：声明了凭据指针的湖仓/HTTP 源缺值时必须零出网并明确失败。"""

from __future__ import annotations

import asyncio

import pytest

from neurova.knowledge.enterprise.connectors_lakehouse import (
    HttpPullAdapter,
    SapOdataAdapter,
    SnowflakeAdapter,
    UnityCatalogAdapter,
)

ADAPTERS = [
    (UnityCatalogAdapter, {"sourceType": "unity_catalog", "base_url": "https://uc.example",
                           "table": "orders", "credential_env": "OPT04_MISSING_TOKEN"}),
    (SnowflakeAdapter, {"sourceType": "snowflake", "base_url": "https://sf.example",
                        "query": "SELECT id FROM orders", "watermark_column": "id",
                        "credential_env": "OPT04_MISSING_TOKEN"}),
    (SapOdataAdapter, {"sourceType": "sap_odata", "base_url": "https://sap.example",
                       "entity_set": "Orders", "credential_env": "OPT04_MISSING_TOKEN"}),
    (HttpPullAdapter, {"sourceType": "http_pull", "url": "https://http.example/rows",
                       "credential_env": "OPT04_MISSING_TOKEN"}),
]


@pytest.mark.parametrize("adapterClass,descriptor", ADAPTERS)
def test_missingCredentialRejectsFetchBeforeNetwork(monkeypatch, adapterClass, descriptor):
    import neurova.knowledge.enterprise.connectors_lakehouse as connectors

    monkeypatch.delenv("OPT04_MISSING_TOKEN", raising=False)

    def unexpectedNetwork(*args, **kwargs):
        raise AssertionError("缺凭据时不应出网")

    monkeypatch.setattr(connectors.httpx, "get", unexpectedNetwork)
    adapter = adapterClass(descriptor, "missing-secret", "default")

    with pytest.raises(ValueError, match="凭据缺失"):
        asyncio.run(adapter.fetchBatch(None, 10))


@pytest.mark.parametrize("adapterClass,descriptor", ADAPTERS)
def test_missingCredentialHealthIsErrorBeforeNetwork(monkeypatch, adapterClass, descriptor):
    import neurova.knowledge.enterprise.connectors_lakehouse as connectors

    monkeypatch.delenv("OPT04_MISSING_TOKEN", raising=False)

    def unexpectedNetwork(*args, **kwargs):
        raise AssertionError("缺凭据时不应出网")

    monkeypatch.setattr(connectors.httpx, "get", unexpectedNetwork)
    adapter = adapterClass(descriptor, "missing-secret", "default")

    health = asyncio.run(adapter.health())

    assert health.status == "error"
    assert "凭据缺失" in health.reason


@pytest.mark.parametrize("adapterClass,descriptor", ADAPTERS)
def test_missingCredentialPointerRejectsHealthAndFetch(monkeypatch, adapterClass, descriptor):
    import neurova.knowledge.enterprise.connectors_lakehouse as connectors

    publicDescriptor = {key: value for key, value in descriptor.items() if key != "credential_env"}

    def unexpectedNetwork(*args, **kwargs):
        raise AssertionError("缺凭据时不应出网")

    monkeypatch.setattr(connectors.httpx, "get", unexpectedNetwork)
    adapter = adapterClass(publicDescriptor, "missing-secret", "default")

    health = asyncio.run(adapter.health())
    assert health.status == "error"
    assert "凭据缺失" in health.reason
    with pytest.raises(ValueError, match="凭据缺失"):
        asyncio.run(adapter.fetchBatch(None, 10))
