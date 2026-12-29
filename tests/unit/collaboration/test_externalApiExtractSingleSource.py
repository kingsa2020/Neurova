"""R01：嵌套字段提取只保留一份实现，旧名仅作兼容别名。

- `_extract` 与 `_deep_extract` 曾为同体双份实现；现统一由 `_extract`
  实现，内部调用方不得再调用 `_deep_extract`；
- 保留 `_deep_extract` 名称作为同一函数对象的兼容别名（冻结契约快照仍覆盖）；
- 覆盖顶层优先、data 包装层、缺键、非字典与默认值语义。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from neurova.collaboration.neurflow import external_api as api


def _extractHelperDefsAndCalls():
    tree = ast.parse(Path(api.__file__).read_text(encoding="utf-8"))
    defs = [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in {"_extract", "_deep_extract"}
    ]
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in {"_extract", "_deep_extract"}:
                calls.append(func.id)
    return defs, calls


def testExtractionHelperHasSingleDefinitionAndCallersUseCanonicalName():
    defs, calls = _extractHelperDefsAndCalls()

    assert defs == ["_extract"], f"_extract/_deep_extract 只允许存在一份函数定义，实际 {defs}"
    assert "_deep_extract" not in calls, (
        f"内部调用方必须统一走 _extract，仍有 {calls.count('_deep_extract')} 处调用 _deep_extract"
    )


def testLegacyDeepExtractNameIsSameFunctionObject():
    assert api._deep_extract is api._extract, "_deep_extract 必须只是 _extract 的兼容别名，不得再保留第二份实现"


def testExtractCoversNestedDictMissingKeysAndDefaults():
    nested_payload = {"data": {"reviews": [{"id": "r-1"}], "prices": {"SKU1": {"price": 12}}}}

    assert api._extract(nested_payload, ["items", "reviews"]) == [{"id": "r-1"}]
    assert api._extract(nested_payload, ["prices"]) == {"SKU1": {"price": 12}}
    assert api._extract({"data": {"reviews": []}}, ["items", "reviews"], "fallback") == []
    assert api._extract({"data": [{"items": [1]}]}, ["items"], "missing") == "missing"
    assert api._extract({"other": 1}, ["items", "reviews"], "missing") == "missing"
    assert api._extract([], ["items"], 0) == 0
    assert api._extract(None, ["items"], "missing") == "missing"


def testExtractTopLevelWinsOverDataWrapperAndKeyOrderWins():
    payload = {"prices": {"source": "top"}, "data": {"prices": {"source": "nested"}}}

    assert api._extract(payload, ["prices", "data"]) == {"source": "top"}
    assert api._extract({"data": {"items": [1], "metrics": [2]}}, ["metrics", "items"]) == [2]


def testLegacyDeepExtractAliasKeepsNestedCoverageAndDefaults():
    assert api._deep_extract({"data": {"reviews": [{"id": "r-1"}]}}, ["items", "reviews"]) == [{"id": "r-1"}]
    assert api._deep_extract({"other": 1}, ["items"], "fallback") == "fallback"


@pytest.mark.asyncio
async def testLegacyDeepExtractCallersNowRouteThroughSharedExtract(monkeypatch):
    client = api.CommercePlatformClient()
    calls = []
    original = api._extract

    def recordingExtract(data, keys, default=None):
        calls.append((tuple(keys), data))
        return original(data, keys, default)

    async def fakeGet(url, **kwargs):
        if url.endswith("/reviews"):
            return {"data": {"reviews": [{"id": "review-1"}]}}
        if url.endswith("/competitors"):
            return {"data": {"items": [{"title": "竞品A"}]}}
        return {"data": {"items": [{"clicks": 3}]}}

    monkeypatch.setattr(api, "_extract", recordingExtract)
    monkeypatch.setattr(api, "_http_get", fakeGet)

    reviews = await client.fetch_reviews("shein", "item-1", api_key="ak-test")
    competitors = await client.fetch_competitors("shein", "蓝牙耳机", api_key="ak-test")
    ads = await client.fetch_ad_metrics("shein", ["ad-1"], ["clicks"], api_key="ak-test")

    assert reviews["output"]["items"] == [{"id": "review-1"}]
    assert competitors["output"]["items"] == [{"title": "竞品A"}]
    assert ads["output"]["items"] == [{"clicks": 3}]
    assert [keys for keys, _ in calls] == [
        ("items", "reviews"),
        ("items",),
        ("items", "metrics"),
    ], f"三处原 _deep_extract 调用必须统一走 _extract，实际调用 {calls}"
