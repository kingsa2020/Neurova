# -*- coding: utf-8 -*-
"""F-17：deps 身份别名收口为严格门；仅资源标签端点显式使用 allowQuery 别名。"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.auth_headers import bearerHeaders
from tests.route_table import leafRoutes

_ENDPOINTS_DIR = Path(__file__).resolve().parents[3] / "neurova" / "api" / "endpoints"

# 非资源面模块（审计 F-17 点名的 21 个消费方中除资源标签端点外的 18 个）
_STRICT_MODULES = [
    ("neurova.api.endpoints.analytics", "/v1/analytics"),
    ("neurova.api.endpoints.scheduler", "/v1/scheduler"),
    ("neurova.api.endpoints.trace", "/v1/trace"),
    ("neurova.api.endpoints.console", "/v1/console"),
    ("neurova.api.endpoints.marketplace", "/v1/marketplace"),
    ("neurova.api.endpoints.settings", ""),
    ("neurova.api.endpoints.groups_api", "/v1/groups"),
    ("neurova.api.endpoints.build_mode", "/v1/build"),
    ("neurova.api.endpoints.channels", "/v1/channel-adapters"),
    ("neurova.api.endpoints.session_sync", "/v1/sync"),
    ("neurova.api.endpoints.studio_api", "/v1/studio"),
    ("neurova.api.endpoints.text_evolution_api", "/v1/evolution"),
    ("neurova.api.endpoints.skill_pool_api", "/v1/skill-pool"),
    ("neurova.api.endpoints.enhanced_memory_search_api", "/v1/enhanced-memory-search"),
    ("neurova.api.endpoints.memory_settings_api", "/v1/memory-settings"),
    ("neurova.api.endpoints.knowledge_categories_api", "/v1/knowledge/categories"),
    ("neurova.api.endpoints.console_annotations", "/v1/console"),
    ("neurova.api.endpoints.console_runs", "/v1/console"),
]


def _adminToken() -> str:
    headers = bearerHeaders("admin", role="admin")
    return headers["Authorization"].split(" ", 1)[1]


def _firstGetPath(module) -> str:
    paths = [
        r.path for r in leafRoutes(module.router)
        if "GET" in (getattr(r, "methods", None) or set())
    ]
    assert paths, f"{module.__name__} 没有 GET 路由可供探测"
    plain = [p for p in paths if "{" not in p]
    chosen = plain[0] if plain else paths[0]
    import re as _re
    return _re.sub(r"\{[^}]+\}", "probe", chosen)


class TestDepsIdentityAliases:
    def testDepsDefaultIsStrictAndQueryAliasIsExplicit(self):
        from neurova.api import auth as authMod
        from neurova.api import deps as depsMod

        assert depsMod.get_current_user is authMod.get_current_user, (
            "deps.get_current_user 必须与严格门同对象，不能再是 query-token 变体")
        assert depsMod.get_optional_user is authMod.get_optional_user
        assert depsMod.get_current_user_allowQuery is authMod.get_current_userWithQueryToken
        assert depsMod.get_optional_user_allowQuery is authMod.get_optional_userWithQueryToken

    def testNoEndpointImportsAmbiguousDepsIdentity(self):
        offenders = []
        allowQueryModules = set()
        for path in sorted(_ENDPOINTS_DIR.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or node.module != "neurova.api.deps":
                    continue
                for alias in node.names:
                    if alias.name in (
                        "get_current_user", "get_optional_user",
                        "get_current_userWithQueryToken", "get_optional_userWithQueryToken",
                    ):
                        offenders.append(f"{path.name}: {alias.name}")
                    elif alias.name in (
                        "get_current_user_allowQuery", "get_optional_user_allowQuery",
                    ):
                        allowQueryModules.add(path.name)
        assert offenders == [], "端点仍从 deps 导入模糊身份名（会吃 query token）：\n" + "\n".join(offenders)
        assert allowQueryModules <= {"generation.py", "console_files.py", "workspace_files.py"}, (
            f"allowQuery 别名只能用于资源标签端点，实得：{sorted(allowQueryModules)}")


class TestStrictEndpointRejectsQueryToken:
    @pytest.mark.parametrize("modulePath,mount", _STRICT_MODULES)
    def testNonResourceEndpointRejectsQueryToken(self, modulePath, mount):
        import importlib

        module = importlib.import_module(modulePath)
        path = _firstGetPath(module)
        url = (mount + path) if path.startswith("/") else (mount + ("/" + path if path else ""))
        url = url or "/"
        app = FastAPI()
        app.include_router(module.router, prefix=mount)
        client = TestClient(app)
        token = _adminToken()
        byQuery = client.get(url, params={"access_token": token})
        assert byQuery.status_code == 401, (
            f"{modulePath} {url} 仍接受 ?access_token=（实得 {byQuery.status_code}）")

    def testHeaderPathStillWorksOnStrictEndpoint(self):
        from neurova.api.endpoints import scheduler as schedulerMod

        app = FastAPI()
        app.include_router(schedulerMod.router, prefix="/v1/scheduler")
        token = _adminToken()
        resp = TestClient(app).get(
            "/v1/scheduler/status", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code != 401, f"正常 Authorization 头被误伤：{resp.status_code}"


class TestResourceTagEndpointKeepsQueryToken:
    def testGenerationFileConsoleDownloadAndWorkspaceZipAcceptQueryToken(self, monkeypatch, tmp_path):
        from neurova.api.endpoints import console as consoleMod
        from neurova.api.endpoints import console_files, generation, workspace_files

        monkeypatch.setattr(consoleMod, "_CONSOLE_UPLOAD_DIR", tmp_path / "uploads")
        token = _adminToken()
        cases = [
            (generation.router, "/v1/generation", "/files/nope.png"),
            (console_files.router, "/v1/console", "/uploads/none.txt"),
            (workspace_files.router, "/v1/workspace", "/ghost/files/zip"),
        ]
        for router, mount, path in cases:
            app = FastAPI()
            app.include_router(router, prefix=mount)
            resp = TestClient(app).get(mount + path, params={"access_token": token})
            assert resp.status_code not in (401, 403), (
                f"资源标签端点 {mount}{path} 把 query token 打死了：{resp.status_code} {resp.text[:120]}")
