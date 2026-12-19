# -*- coding: utf-8 -*-
"""NEW-API-5：/v1/mcp/agent-tools 307 归一不应进入 OpenAPI 造成重复 Operation ID。"""
from __future__ import annotations

import warnings


def testAgentToolsRedirectRouteNotInOpenApiAndNoDuplicateOperationId():
    from neurova.api.app import create_app

    app = create_app()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        schema = app.openapi()
    assert "/v1/mcp/agent-tools" not in schema.get("paths", {}), (
        "307 归一路由不应进入 OpenAPI（与 Mount 同路径会生成重复 Operation ID）")
    assert not any(
        "Duplicate Operation ID" in str(getattr(w, "message", w)) for w in caught
    ), [str(getattr(w, "message", w)) for w in caught]
    # 路由本身仍在 app.routes 中承担无尾斜杠归一（行为由 TestAppWiring 覆盖）
    assert any(
        getattr(r, "path", "") == "/v1/mcp/agent-tools" and type(r).__name__ == "APIRoute"
        for r in app.router.routes
    )
