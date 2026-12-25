# -*- coding: utf-8 -*-
"""路由匹配上下文预热回归判据（启动性能 2026-12-25）。

根因：FastAPI 0.165 的 include_router 为惰性路由上下文（`_IncludedRouter`）——
首次请求匹配时一次性构建全部 included router 的 dependant/model field，实测
完整应用首个 /health 请求在路由匹配阶段耗 ~1.0s。`warmRouteMatching` 在启动期
后台线程用不命中任何路由的合成 scope 走一遍顶层路由 matches()，把这份构造成本
从首请求就绪路径上移走。
"""
from __future__ import annotations

from fastapi import APIRouter, FastAPI


def _buildSampleApp():
    router = APIRouter()
    called = []

    @router.get("/ping")
    async def ping():
        called.append("ping")
        return {"ok": True}

    app = FastAPI()
    app.include_router(router, prefix="/api/v1/demo")
    return app, called


class TestWarmRouteMatching:
    def testWarmPopulatesIncludedRouterCandidatesWithoutCallingHandlers(self):
        from neurova.api.app_registry import warmRouteMatching

        app, called = _buildSampleApp()
        included = [r for r in app.router.routes if hasattr(r, "_effective_candidates")]
        assert included, "FastAPI 0.165 include_router 应产生惰性 included router"
        assert all(r._effective_candidates == [] for r in included)

        warmRouteMatching(app)

        assert all(r._effective_candidates for r in included), (
            "预热后 included router 的有效候选应已构建，首请求不再付构建成本"
        )
        assert called == [], "预热只做路由匹配，不得触发任何端点 handler"

    def testWarmIsIdempotent(self):
        from neurova.api.app_registry import warmRouteMatching

        app, _ = _buildSampleApp()
        warmRouteMatching(app)
        before = [len(r._effective_candidates) for r in app.router.routes
                  if hasattr(r, "_effective_candidates")]
        warmRouteMatching(app)
        after = [len(r._effective_candidates) for r in app.router.routes
                 if hasattr(r, "_effective_candidates")]
        assert after == before, "重复预热应复用已构建候选，不重复膨胀"