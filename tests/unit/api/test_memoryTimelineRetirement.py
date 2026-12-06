# -*- coding: utf-8 -*-
"""Memory Timeline 双端死功能退役守卫（审计 2026-12-03 P3）。

背景：后端 memory_timeline_api 四个端点全部显式 501，前端 memory.ts 四个
客户端函数零页面消费。处置为整体退役：模块文件 + 注册表行 + 前端函数与
类型一并删除——不保留"注册表还在、文件没了"的半删（启动期 ERROR 日志
常驻），也不让路由继续挂进对外契约。判据分四段：可导入性、文件存在性、
注册表行、真装配路由表。
"""

import importlib
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENDPOINT_MODULE = PROJECT_ROOT / "neurova" / "api" / "endpoints" / "memory_timeline_api.py"


def _registeredModules() -> set:
    import neurova.api.endpoints as endpoints_pkg

    return {module for module, _prefix, _desc in endpoints_pkg.ENDPOINT_MODULES}


class TestEndpointModuleIsGone:
    def test_endpoint_module_not_importable(self):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("neurova.api.endpoints.memory_timeline_api")

    def test_endpoint_file_removed(self):
        assert not ENDPOINT_MODULE.is_file(), (
            "memory_timeline_api.py 仍在仓里——四个端点全是 501，无任何非测试消费者"
        )

    def test_registry_has_no_entry(self):
        offenders = sorted(m for m in _registeredModules() if m.endswith(".memory_timeline_api"))
        assert not offenders, (
            f"端点注册表仍挂着已退役面：{offenders} —— 半删（文件没了、注册表还在）"
            "会让启动期 ERROR 日志常驻。"
        )


class TestMountedRouteIsGone:
    def test_no_mounted_leaf_route_under_retired_prefix(self):
        from neurova.api.app import create_app
        from tests.route_table import mountedLeafRoutes

        paths = {path for path, _route in mountedLeafRoutes(create_app())}
        offenders = sorted(p for p in paths if p.startswith("/api/v1/memory-timeline"))
        assert not offenders, (
            f"真装配路由表里仍有该前缀：{offenders} —— 退役必须真的从对外契约里消失"
        )
