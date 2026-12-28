# -*- coding: utf-8 -*-
"""导出器 operationId 归一化判据。

根因回归：归一化曾用 `route.path`（未挂载前缀的局部路径）拼 operationId，
不同前缀下同名同局部路径的端点会撞成同一个标识；多方法路由还会把全部
方法钉成同一个 `get+post` 形态。这里用合成应用钉住四条契约：

1. 归一化后全表 operationId 唯一；
2. 标识由完整挂载路径 + 当前 HTTP 方法生成（与 FastAPI 缺省公式同形）；
3. 显式声明的 operation_id 原样保留；
4. 重复导出/重复归一化结果一致，含 `{param:path}` 转换器路径。
"""
from __future__ import annotations

import json
import warnings
from collections import Counter
from pathlib import Path

from fastapi import APIRouter, FastAPI

import scripts.export_openapi as export_openapi

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _schema(app: FastAPI) -> dict:
    # 多方法路由在 FastAPI 生成期会报 Duplicate Operation ID 警告——那正是
    # 归一化要收口的现象，测试里静音但由断言验唯一性。
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        return app.openapi()


def _buildApp() -> FastAPI:
    app = FastAPI()

    templatesRouter = APIRouter()

    def list_templates():
        return []

    templatesRouter.add_api_route("/templates", list_templates, methods=["GET"])
    app.include_router(templatesRouter, prefix="/api/v1/image")
    app.include_router(templatesRouter, prefix="/api/v1/builder")

    logsRouter = APIRouter()

    def list_logs():
        return []

    logsRouter.add_api_route("", list_logs, methods=["GET"])
    app.include_router(logsRouter, prefix="/api/v1/logs")
    app.include_router(logsRouter, prefix="/api/v1/logs-api")

    itemsRouter = APIRouter()

    def multiItem():
        return {}

    itemsRouter.add_api_route("/items", multiItem, methods=["POST", "GET"])
    app.include_router(itemsRouter, prefix="/api/v1")

    customRouter = APIRouter()

    def customOp():
        return {}

    customRouter.add_api_route(
        "/custom", customOp, methods=["GET"], operation_id="customOperationId"
    )
    app.include_router(customRouter, prefix="/api/v1")

    plansRouter = APIRouter()

    def readDocument(name: str):
        return name

    plansRouter.add_api_route("/documents/{name:path}", readDocument, methods=["GET"])
    app.include_router(plansRouter, prefix="/api/v1/plans")

    return app


def _operationIds(schema: dict) -> dict:
    return {
        (path, method): operation["operationId"]
        for path, pathItem in schema.get("paths", {}).items()
        for method, operation in pathItem.items()
        if isinstance(operation, dict) and "operationId" in operation
    }


def testNormalizeOperationIdsAreUniqueAcrossMountedPrefixes():
    app = _buildApp()
    schema = _schema(app)

    export_openapi._normalizeOperationIds(app, schema)

    operationIds = _operationIds(schema)
    duplicated = {key: count for key, count in Counter(operationIds.values()).items() if count > 1}
    assert not duplicated, f"归一化后仍有重复 operationId：{duplicated}"
    assert operationIds[("/api/v1/image/templates", "get")] == (
        "list_templates_api_v1_image_templates_get"
    )
    assert operationIds[("/api/v1/builder/templates", "get")] == (
        "list_templates_api_v1_builder_templates_get"
    )
    assert operationIds[("/api/v1/logs", "get")] == "list_logs_api_v1_logs_get"
    assert operationIds[("/api/v1/logs-api", "get")] == "list_logs_api_v1_logs_api_get"


def testNormalizeOperationIdsUseCurrentMethodAndStayIdenticalAcrossRuns():
    app = _buildApp()
    schema = _schema(app)
    export_openapi._normalizeOperationIds(app, schema)
    firstRun = _operationIds(schema)
    assert firstRun[("/api/v1/items", "get")] == "multiItem_api_v1_items_get"
    assert firstRun[("/api/v1/items", "post")] == "multiItem_api_v1_items_post"
    assert firstRun[("/api/v1/custom", "get")] == "customOperationId"

    secondSchema = _schema(app)
    export_openapi._normalizeOperationIds(app, secondSchema)
    export_openapi._normalizeOperationIds(app, secondSchema)
    assert _operationIds(secondSchema) == firstRun


def testNormalizeRewritesStaleIdForPathConvertorUsingSchemaPath():
    app = _buildApp()
    schema = _schema(app)
    schema["paths"]["/api/v1/plans/documents/{name}"]["get"]["operationId"] = "staleOperationId"

    export_openapi._normalizeOperationIds(app, schema)

    assert (
        schema["paths"]["/api/v1/plans/documents/{name}"]["get"]["operationId"]
        == "readDocument_api_v1_plans_documents__name__get"
    )


def testShippedOpenApiSnapshotHasUniqueOperationIds():
    snapshotPath = PROJECT_ROOT / "contracts" / "openapi.snapshot.json"
    snapshot = json.loads(snapshotPath.read_text(encoding="utf-8"))
    operationIds = [
        operation["operationId"]
        for pathItem in snapshot.get("openapi", {}).get("paths", {}).values()
        for operation in pathItem.values()
        if isinstance(operation, dict) and "operationId" in operation
    ]
    duplicated = {
        operationId: count
        for operationId, count in Counter(operationIds).items()
        if count > 1
    }
    assert operationIds, "契约快照里没有任何 operationId"
    assert not duplicated, f"契约快照仍含重复 operationId：{duplicated}"
