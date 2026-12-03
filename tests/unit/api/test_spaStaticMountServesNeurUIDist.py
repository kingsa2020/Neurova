# -*- coding: utf-8 -*-
"""fnOS/网关形态 SPA 根路服务守卫。

背景（2026-12-03 fnOS fpk 实测）：桌面 iframe 指向 ``http://<nas>:9528/``，
但 ``create_app()`` 从不挂静态面，``start_prod`` 拷进 ``neurova/static`` 的
NeurUI 构建产物**只写不读**——桌面窗口黑屏、裸 ``GET /`` 回
``{"detail":"Not Found"}``。本组用例钉住挂载缝：index/资源/SPA 深链可服务，
API 前缀不被回退吞掉，越权路径不越出静态根，目录缺席时保持原 404（开发态
走 Vite 8100 不受影响）。
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.app import _registerSpaStatic


def _build_static_root(tmp_path):
    staticDir = tmp_path / "static"
    staticDir.mkdir()
    (staticDir / "index.html").write_text("<!doctype html><div id=app>spa</div>", encoding="utf-8")
    assets = staticDir / "assets"
    assets.mkdir()
    (assets / "index-abc123.js").write_text("console.log('spa')", encoding="utf-8")
    (staticDir / "favicon.ico").write_bytes(b"\x00\x01")
    return staticDir


def _appWithSpa(staticDir):
    # 与生产 create_app 同姿态：文档面已移除（/docs /redoc /openapi.json 应 404）
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    assert _registerSpaStatic(app, staticDir=staticDir) is True
    return app


def test_rootServesIndexHtml(tmp_path):
    client = TestClient(_appWithSpa(_build_static_root(tmp_path)))
    response = client.get("/")
    assert response.status_code == 200
    assert "id=app" in response.text
    assert response.headers["content-type"].startswith("text/html")


def test_hashedAssetsAndFilesServed(tmp_path):
    client = TestClient(_appWithSpa(_build_static_root(tmp_path)))
    asset = client.get("/assets/index-abc123.js")
    assert asset.status_code == 200
    assert "console.log" in asset.text
    icon = client.get("/favicon.ico")
    assert icon.status_code == 200


def test_spaDeepLinkFallsBackToIndex(tmp_path):
    client = TestClient(_appWithSpa(_build_static_root(tmp_path)))
    for deepLink in ("/chat/abc", "/settings/profile"):
        response = client.get(deepLink)
        assert response.status_code == 200
        assert "id=app" in response.text


def test_apiPrefixesKeepHonest404(tmp_path):
    client = TestClient(_appWithSpa(_build_static_root(tmp_path)))
    for apiPath in ("/v1/not-a-route", "/v1", "/api/not-a-route", "/health", "/metrics", "/docs", "/openapi.json"):
        response = client.get(apiPath)
        assert response.status_code == 404, apiPath
        assert "id=app" not in response.text, apiPath


def test_pathTraversalCannotEscapeStaticRoot(tmp_path):
    staticDir = _build_static_root(tmp_path)
    (tmp_path / "secret.txt").write_text("top-secret", encoding="utf-8")
    client = TestClient(_appWithSpa(staticDir))
    response = client.get("/%2e%2e/secret.txt")
    assert response.status_code == 404
    assert "top-secret" not in response.text


def test_missingStaticDirRegistersNothing(tmp_path):
    app = FastAPI()
    assert _registerSpaStatic(app, staticDir=tmp_path / "absent") is False
    client = TestClient(app)
    assert client.get("/").status_code == 404
