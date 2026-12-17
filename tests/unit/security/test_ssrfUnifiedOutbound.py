"""C4：出站 SSRF 统一边界（负一屏 / 插件源 / 浏览器下载 / searxng）。

根因：
- 负一屏 push_url 用户可改且无白名单/仅 https，把含 authCode 的 POST 发往任意地址；
- 插件源 urllib.request.urlopen 自动跟随重定向，重定向目标已被访问后才复查 host，
  且未过 url_guard；registerSource 放行私网/回环 host；
- 浏览器下载 ctx.request.get(url) 无 SSRF 门且跟随重定向；
- searxng 抓取未传 url_validator（只守首跳/完全不守）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


# ── 负一屏 push_url ────────────────────────────────────────────────────────


class TestNegativeScreenPushUrlBoundary:
    @pytest.mark.asyncio
    async def testNonVendorOrNonHttpsPushUrlRejectedBeforeNetwork(self, monkeypatch):
        import aiohttp

        from neurova.notifications.negative_screen import NegativeScreenPusher

        class _BombSession:
            def __init__(self, *a, **k):
                called.append(True)
                raise AssertionError("非法 push_url 不应发起网络请求")

        called = []
        monkeypatch.setattr(aiohttp, "ClientSession", _BombSession)
        pusher = NegativeScreenPusher()
        for bad in (
            "http://127.0.0.1:9527/api/v1/chat",
            "http://169.254.169.254/latest/meta-data/",
            "https://evil.example/collect",
            "https://hiboard-claw-drcn.ai.dbankcloud.cn.evil.example/x",
            "ftp://hiboard-claw-drcn.ai.dbankcloud.cn/x",
        ):
            result = await pusher._execute_push(bad, {"data": {"authCode": "secret"}}, "t1")
            assert result.success is False
            assert result.error, f"非法 push_url 未给出拒因: {bad}"
        assert called == [], "非法 push_url 仍在校验前创建了网络会话"

    @pytest.mark.asyncio
    async def testVendorHttpsPushUrlStillAllowedAndNoRedirectsFollowed(self, monkeypatch):
        import aiohttp

        from neurova.notifications.negative_screen import NegativeScreenPusher

        seen = {}

        class _Resp:
            status = 302

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def json(self):
                return {"code": "302", "desc": "redirect"}

        class _Session:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def post(self, url, **kwargs):
                seen["url"] = url
                seen["kwargs"] = kwargs
                return _Resp()

        monkeypatch.setattr(aiohttp, "ClientSession", _Session)
        pusher = NegativeScreenPusher()
        result = await pusher._execute_push(
            "https://hiboard-claw-drcn.ai.dbankcloud.cn/distribution/message/cloud/claw/msg/upload",
            {"data": {"authCode": "secret"}}, "t2",
        )
        assert result.success is False
        assert seen["kwargs"].get("allow_redirects") is False, (
            "必须禁止携带 authCode 跟随重定向"
        )

    def testSettingsEndpointRejectsDisallowedPushUrl(self, tmp_path):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import negative_screen_settings as ns_ep
        from neurova.notifications.negative_screen import NegativeScreenConfigManager

        manager = NegativeScreenConfigManager(data_dir=str(tmp_path / "negative_screen"))
        app = FastAPI()
        app.include_router(ns_ep.router, prefix="/api/v1/negative-screen")
        app.dependency_overrides[ns_ep._get_config_manager] = lambda: manager
        app.dependency_overrides[ns_ep.get_current_user] = lambda: {
            "user_id": "u1", "username": "u1", "role": "user",
        }
        client = TestClient(app)

        resp = client.put("/api/v1/negative-screen",
                          json={"push_url": "http://127.0.0.1:9527/steal"})
        assert resp.status_code == 400, resp.text
        assert manager.get_config("u1") is None


# ── 插件源取回 ─────────────────────────────────────────────────────────────


def _redirectHop(location: str):
    from neurova.http_fetch import HopResult

    return HopResult(status=302, headers={"location": location}, content=b"", location=location)


class TestPluginSourceFetchBoundary:
    def testRegisterSourceRejectsPrivateAndLoopbackHosts(self, tmp_path):
        from neurova.plugins import plugin_sources

        root = str(tmp_path / "plugins")
        for host, base in (
            ("127.0.0.1", "http://127.0.0.1:9000/"),
            ("localhost", "http://localhost:9000/"),
            ("10.0.0.5", "http://10.0.0.5/"),
            ("169.254.169.254", "http://169.254.169.254/"),
            ("::1", "http://[::1]:9000/"),
        ):
            with pytest.raises(plugin_sources.PluginSourceError):
                plugin_sources.registerSource(root, host, base)

    def testFetchRejectsUrlGuardDeniedTargetBeforeRequest(self, tmp_path, monkeypatch):
        from neurova.plugins import plugin_sources
        from neurova.security.safe_fetch import SSRFBlockedError

        root = str(tmp_path / "plugins")
        plugin_sources.registerSource(root, "plugins.example.com",
                                      "https://plugins.example.com/")
        calls = []

        def _deny(url, **kwargs):
            raise SSRFBlockedError("目标地址被禁止（198.18.0.1）")

        def _boom(*a, **k):
            calls.append(a)
            raise AssertionError("url_guard 拒绝后不得发出请求")

        monkeypatch.setattr(plugin_sources, "assertHopAllowed", _deny, raising=False)
        monkeypatch.setattr(plugin_sources, "_requestOnce", _boom, raising=False)

        with pytest.raises(plugin_sources.PluginSourceError) as exc:
            plugin_sources.fetchArchive(root, "https://plugins.example.com/x.zip")
        assert exc.value.reason == plugin_sources.REASON_SOURCE_NOT_ALLOWED
        assert calls == []

    def testRedirectToUnregisteredHostDeniedBeforeSecondRequest(self, tmp_path, monkeypatch):
        from neurova.plugins import plugin_sources

        root = str(tmp_path / "plugins")
        plugin_sources.registerSource(root, "plugins.example.com",
                                      "https://plugins.example.com/")
        calls = []

        def _once(url, **kwargs):
            calls.append(url)
            return _redirectHop("https://evil.example/x.zip")

        monkeypatch.setattr(plugin_sources, "assertHopAllowed",
                            lambda url, **k: SimpleNamespace(addresses=()), raising=False)
        monkeypatch.setattr(plugin_sources, "_requestOnce", _once, raising=False)

        with pytest.raises(plugin_sources.PluginSourceError) as exc:
            plugin_sources.fetchArchive(root, "https://plugins.example.com/x.zip")
        assert exc.value.reason == plugin_sources.REASON_SOURCE_NOT_ALLOWED
        assert calls == ["https://plugins.example.com/x.zip"], (
            "重定向目标未过白名单前不得发出第二跳请求"
        )


# ── 浏览器下载 ─────────────────────────────────────────────────────────────


class TestBrowserDownloadBoundary:
    @staticmethod
    def _backend():
        from unittest.mock import AsyncMock, MagicMock

        from neurova.computer_use.browser_manager import PlaywrightBackend

        b = PlaywrightBackend({})
        page = MagicMock()
        page.url = "https://example.com/page"
        page.title = AsyncMock(return_value="t")
        context = MagicMock()
        response = MagicMock()
        response.status = 200
        response.headers = {}
        response.body = AsyncMock(return_value=b"file-bytes")
        context.request = MagicMock()
        context.request.get = AsyncMock(return_value=response)
        b._context = context
        b._tabs = {"tab_t": {"page": page, "generation": 1}}
        b._active_target_id = "tab_t"
        return b, context

    @pytest.mark.asyncio
    async def testPrivateUrlRejectedBeforePlaywrightRequest(self, monkeypatch):
        import neurova.computer_use.playwright_actions as actions

        b, context = self._backend()
        monkeypatch.setattr(actions, "resolvePublicUrl", lambda url, **k: (_ for _ in ()).throw(
            ValueError("目标地址被禁止（127.0.0.1 位于 127.0.0.0/8）")))
        result = await b.download_file("http://127.0.0.1:9527/secret")
        assert result.success is False
        assert "安全校验" in (result.error or "") or "禁止" in (result.error or "")
        context.request.get.assert_not_called()

    @pytest.mark.asyncio
    async def testRedirectToPrivateTargetRejected(self, monkeypatch):
        import neurova.computer_use.playwright_actions as actions

        b, context = self._backend()
        valid = SimpleNamespace(scheme="https", host="example.com", port=443,
                                addresses=("93.184.216.34",), directConnectable=True)

        def _resolve(url, **k):
            if "127.0.0.1" in url:
                raise ValueError("目标地址被禁止（127.0.0.1）")
            return valid

        monkeypatch.setattr(actions, "resolvePublicUrl", _resolve, raising=False)
        resp = SimpleNamespace(status=302, headers={"location": "http://127.0.0.1:9000/x"},
                               body=None)
        context.request.get = __import__("unittest.mock", fromlist=["AsyncMock"]).AsyncMock(
            return_value=resp)

        result = await b.download_file("https://example.com/start")
        assert result.success is False
        assert "安全校验" in (result.error or "") or "禁止" in (result.error or "")
        assert context.request.get.await_count == 1, "重定向目标被拒后不得继续请求"


# ── searxng ────────────────────────────────────────────────────────────────


class TestSearxngFetchValidated:
    def testBlockingFetchFromSearxngReceivesUrlValidator(self):
        from neurova.security.url_guard import resolvePublicUrl
        from neurova.tool_layers import web_research_tools

        recorded = {}

        class _Probe(web_research_tools.WebResearchToolsMixin):
            def _blocking_fetch(self, url, user_agent, timeout=10, url_validator=None):
                recorded["url"] = url
                recorded["validator"] = url_validator
                return '{"results": []}'

        probe = _Probe()
        probe._searxng_search("hello", "https://searx.example.com")
        assert recorded["validator"] is resolvePublicUrl, (
            "searxng 抓取必须把 url_validator=resolvePublicUrl 传给抓取层"
        )
